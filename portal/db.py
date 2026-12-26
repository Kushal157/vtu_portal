"""Dual SQLite / Supabase Postgres database adapter, Fernet encryption, and owner CSV seeding."""
import csv
import os
import re
import secrets
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, g


def normalize_key(title, company):
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").casefold()).strip()
    c = re.sub(r"[^a-z0-9]+", " ", (company or "").casefold()).strip()
    return f"{c}::{t}"


def generate_account_uid():
    """Generate a short, unique, immutable Account ID bound to one student account."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "VTU-" + "".join(secrets.choice(alphabet) for _ in range(8))


def ensure_account_uid(conn, user_row):
    uid_val = (user_row["account_uid"] or "").strip() if "account_uid" in user_row.keys() else ""
    if uid_val:
        return uid_val
    for _ in range(10):
        candidate = generate_account_uid()
        exists = conn.execute("SELECT 1 FROM users WHERE account_uid=?", (candidate,)).fetchone()
        if not exists:
            conn.execute("UPDATE users SET account_uid=? WHERE id=?", (candidate, user_row["id"]))
            conn.commit()
            return candidate
    raise RuntimeError("Could not generate unique account_uid")


def database_url(config=None):
    if config and config.get("DATABASE_URL"):
        return str(config["DATABASE_URL"]).strip()
    return os.environ.get("DATABASE_URL", "").strip()


def is_postgres(url=None):
    u = (url if url is not None else database_url()).lower()
    return u.startswith("postgres://") or u.startswith("postgresql://")


class _DualRow(dict):
    """Row object supporting both dict key lookup (`row['id']`) and positional index (`row[0]`)."""

    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


def _translate_sql_to_pg(sql):
    """Convert portal SQLite SQL statements cleanly to PostgreSQL syntax."""
    s = sql.strip()
    upper = s.upper()

    # Translate INSERT OR IGNORE INTO applications ...
    if upper.startswith("INSERT OR IGNORE INTO APPLICATIONS"):
        s = re.sub(r"(?i)^INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, count=1)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT (user_id, internship_key) DO NOTHING"

    # Translate INSERT OR REPLACE INTO applications ...
    elif upper.startswith("INSERT OR REPLACE INTO APPLICATIONS"):
        s = re.sub(r"(?i)^INSERT\s+OR\s+REPLACE\s+INTO", "INSERT INTO", s, count=1)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + (
                " ON CONFLICT (user_id, internship_key) DO UPDATE SET "
                "category=EXCLUDED.category, status=EXCLUDED.status, source=EXCLUDED.source, "
                "title=EXCLUDED.title, company=EXCLUDED.company, internship_type=EXCLUDED.internship_type, "
                "stipend=EXCLUDED.stipend, fee=EXCLUDED.fee, applied_date=EXCLUDED.applied_date, "
                "recruiter_message=EXCLUDED.recruiter_message, notes=EXCLUDED.notes, updated_at=NOW()"
            )

    # Translate LIKE to ILIKE for case-insensitive search parity with SQLite
    s = re.sub(r"\bLIKE\b", "ILIKE", s, flags=re.I)
    # Translate SQLite `?` placeholders to Postgres `%s`
    s = s.replace("?", "%s")

    wants_lastrowid = (
        s.upper().startswith("INSERT INTO ")
        and "RETURNING " not in s.upper()
        and "ON CONFLICT" not in s.upper()
    )
    if wants_lastrowid:
        s = s.rstrip(";") + " RETURNING id"
    return s, wants_lastrowid


class _PgCursor:
    def __init__(self, raw_cur, lastrowid=None):
        self._cur = raw_cur
        self.lastrowid = lastrowid
        self.rowcount = raw_cur.rowcount

    def _wrap(self, row):
        if row is None:
            return None
        cols = [d.name for d in (self._cur.description or [])]
        return _DualRow(cols, row)

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        if not self._cur.description:
            return []
        cols = [d.name for d in self._cur.description]
        return [_DualRow(cols, r) for r in self._cur.fetchall()]


class _PgConn:
    """Lightweight sqlite3-compatible wrapper around a psycopg v3 connection."""

    def __init__(self, dsn):
        import psycopg
        self._dsn = dsn
        self._conn = psycopg.connect(dsn, autocommit=False)

    def execute(self, sql, params=()):
        pg_sql, wants_lastrowid = _translate_sql_to_pg(sql)
        cur = self._conn.cursor()
        cur.execute(pg_sql, params or None)
        last_id = None
        if wants_lastrowid and cur.description:
            row = cur.fetchone()
            if row:
                last_id = row[0]
        return _PgCursor(cur, lastrowid=last_id)

    def executescript(self, script):
        with self._conn.cursor() as cur:
            cur.execute(script)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def _fernet_instance():
    env_key = os.environ.get("PORTAL_ENCRYPTION_KEY", "").strip()
    if env_key:
        return Fernet(env_key.encode("utf-8"))
    inst_dir = Path(current_app.config["DATABASE"]).parent
    inst_dir.mkdir(parents=True, exist_ok=True)
    key_file = inst_dir / ".fernet.key"
    if key_file.exists():
        key = key_file.read_bytes().strip()
    else:
        key = Fernet.generate_key()
        key_file.write_bytes(key)
    return Fernet(key)


def encrypt_secret(plaintext):
    if not plaintext:
        return None
    return _fernet_instance().encrypt(plaintext.encode("utf-8"))


def decrypt_secret(blob):
    if not blob:
        return ""
    try:
        return _fernet_instance().decrypt(bytes(blob)).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""


def get_db():
    if "db" not in g:
        url = database_url(current_app.config)
        if not current_app.config.get("TESTING") and is_postgres(url):
            g.db = _PgConn(url)
        else:
            conn = sqlite3.connect(current_app.config["DATABASE"], timeout=20)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    conn = get_db()
    if isinstance(conn, _PgConn):
        schema = (Path(__file__).parent / "schema_pg.sql").read_text(encoding="utf-8")
        conn.executescript(schema)
        conn.execute("ALTER TABLE public.users ADD COLUMN IF NOT EXISTS api_token TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE public.users ADD COLUMN IF NOT EXISTS account_uid TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_account_uid ON public.users (account_uid) WHERE account_uid <> ''")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_vtu_email_lower ON public.users (LOWER(vtu_email)) WHERE vtu_email <> ''")
        conn.execute("UPDATE users SET is_paid=1 WHERE is_owner=1")
        missing = conn.execute("SELECT id, account_uid FROM users WHERE account_uid='' OR account_uid IS NULL").fetchall()
        for row in missing:
            ensure_account_uid(conn, row)
        conn.commit()
        return

    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)
    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    migrations = [
        ("is_paid", "INTEGER NOT NULL DEFAULT 0"),
        ("paid_at", "TEXT"),
        ("payment_id", "TEXT NOT NULL DEFAULT ''"),
        ("payment_ref", "TEXT NOT NULL DEFAULT ''"),
        ("api_token", "TEXT NOT NULL DEFAULT ''"),
        ("account_uid", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, spec in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {spec}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_account_uid ON users(account_uid) WHERE account_uid <> ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_vtu_email_lower ON users(LOWER(vtu_email)) WHERE vtu_email <> ''")
    conn.execute("UPDATE users SET is_paid=1 WHERE is_owner=1")
    missing = conn.execute("SELECT id, account_uid FROM users WHERE account_uid='' OR account_uid IS NULL").fetchall()
    for row in missing:
        ensure_account_uid(conn, row)
    conn.commit()


def open_standalone_db(db_path, db_url=None):
    """Open a DB connection outside a Flask request (for the background scheduler)."""
    url = db_url if db_url is not None else database_url()
    if is_postgres(url):
        return _PgConn(url)
    conn = sqlite3.connect(db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def user_stats(conn, user_id):
    rows = conn.execute(
        "SELECT status, count(*) AS cnt FROM applications WHERE user_id=? GROUP BY status",
        (user_id,),
    ).fetchall()
    counts = {r["status"]: r["cnt"] for r in rows}
    total = sum(counts.values())
    return {
        "total": total,
        "shortlisted": counts.get("Shortlisted", 0),
        "applied": counts.get("Applied", 0),
        "rejected": counts.get("Rejected", 0),
        "withdrawn": counts.get("Withdrawn", 0),
        "expired": counts.get("Expired", 0),
        "under_scrutiny": counts.get("Under Scrutiny", 0),
        "company_full": counts.get("Company Full", 0) + counts.get("LIMIT_REACHED", 0),
        "deadline_passed": counts.get("Deadline Passed", 0),
        "raw": counts,
    }


def seed_owner_from_csv(conn, user_id, csv_path):
    """Import owner's existing CSV tracker idempotently without overwriting newer statuses."""
    path = Path(csv_path)
    if not path.exists():
        return 0
    inserted = 0
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            title = (row.get("Title") or "").strip()
            company = (row.get("Company") or "").strip()
            if not title and not company:
                continue
            status = (row.get("Status") or "Tracked").strip()
            if status.upper() == "LIMIT_REACHED":
                status = "Company Full"
            key = normalize_key(title, company)
            cur = conn.execute(
                """INSERT OR IGNORE INTO applications
                   (user_id, internship_key, category, status, source, title, company,
                    internship_type, stipend, fee, applied_date, notes)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    user_id,
                    key,
                    (row.get("Category") or "APPLICATION").strip(),
                    status,
                    (row.get("Source") or "Seed CSV").strip(),
                    title,
                    company,
                    (row.get("Type") or "").strip(),
                    (row.get("Stipend") or "").strip(),
                    (row.get("Fee") or "").strip(),
                    (row.get("Applied_Date") or "").strip(),
                    (row.get("Notes") or "").strip(),
                ),
            )
            if cur.rowcount:
                inserted += 1
    conn.commit()
    return inserted
