"""SQLite helpers, Fernet credential encryption, and owner CSV seeding."""
import csv
import os
import re
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, g


def normalize_key(title, company):
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").casefold()).strip()
    c = re.sub(r"[^a-z0-9]+", " ", (company or "").casefold()).strip()
    return f"{c}::{t}"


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
    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    conn = get_db()
    conn.executescript(schema)
    # Safe additive migrations for existing SQLite databases.
    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    migrations = [
        ("is_paid", "INTEGER NOT NULL DEFAULT 0"),
        ("paid_at", "TEXT"),
        ("payment_id", "TEXT NOT NULL DEFAULT ''"),
        ("payment_ref", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, spec in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {spec}")
    # Owner always has lifetime access.
    conn.execute("UPDATE users SET is_paid=1 WHERE is_owner=1")
    conn.commit()


def open_standalone_db(db_path):
    """Open a DB connection outside a Flask request (for the background scheduler)."""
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
            # Normalize legacy labels from CSV cleanly for dashboard counters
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
