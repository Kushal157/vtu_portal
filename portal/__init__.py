"""Multi-user VTU Internship Auto-Apply Portal (Option A Remote Trigger + Option B Scheduler)."""
from datetime import datetime, timezone
from functools import wraps
from io import BytesIO
import os
from pathlib import Path
import secrets
import xml.etree.ElementTree as ET
import zipfile

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import (
    close_db,
    encrypt_secret,
    ensure_account_uid,
    generate_account_uid,
    get_db,
    init_db,
    normalize_key,
    seed_owner_from_csv,
    user_stats,
)
from .payments import (
    LIFETIME_PRICE_INR,
    create_razorpay_order,
    payment_mode,
    payment_page_url,
    razorpay_creds,
    upi_id,
    verify_razorpay_signature,
)
from .scheduler import start_scheduler
from .sheets_sync import sync_owner_sheet
from .vtu_client import DEPARTMENT_KEYWORDS, run_user_apply_job


def _extract_resume_upload(file_storage):
    """Extract plain text from uploaded PDF, DOCX, or TXT resume without storing raw files publicly."""
    if not file_storage or not file_storage.filename:
        return ""
    data = file_storage.read()
    if not data:
        return ""
    ext = Path(file_storage.filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data), strict=False)
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
        return text.strip()[:12000]
    if ext == ".docx":
        with zipfile.ZipFile(BytesIO(data)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        parts = [el.text for el in root.iter() if el.text]
        return " ".join(parts).strip()[:12000]
    return data.decode("utf-8", errors="replace").strip()[:12000]


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    trusted = [
        "localhost", "127.0.0.1",
        ".ngrok-free.app", ".ngrok-free.dev", ".ngrok.app", ".ngrok.io",
    ]
    extra_host = os.environ.get("PORTAL_PUBLIC_HOST", "").strip()
    if extra_host:
        trusted.append(extra_host)

    app.config.update(
        DATABASE=Path(app.instance_path) / "vtu_portal.sqlite3",
        SECRET_KEY=os.environ.get("PORTAL_SECRET_KEY") or os.urandom(32),
        TRUSTED_HOSTS=trusted,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        START_SCHEDULER=True,
    )
    if config:
        app.config.update(config)

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()

    if app.config.get("START_SCHEDULER") and not app.config.get("TESTING"):
        start_scheduler(app.config["DATABASE"])

    def current_user():
        uid = session.get("user_id")
        if not uid:
            return None
        return get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return redirect(url_for("login"))
            return fn(user, *args, **kwargs)
        return wrapper

    @app.get("/")
    def home():
        if session.get("user_id"):
            return redirect(url_for("dashboard"))
        return redirect(url_for("login"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()
            full_name = request.form.get("full_name", "").strip()
            password = request.form.get("password", "")
            department = request.form.get("department", "CSE").strip() or "CSE"
            resume_file = request.files.get("resume_file")
            resume_text = request.form.get("resume_text", "").strip()[:12000]
            if resume_file and resume_file.filename:
                try:
                    extracted = _extract_resume_upload(resume_file)
                    if extracted:
                        resume_text = extracted
                except Exception:
                    flash("Could not read that resume file. Upload a readable PDF, DOCX, or TXT.")
                    return render_template("auth.html", mode="register", departments=list(DEPARTMENT_KEYWORDS))
            if len(username) < 3 or "@" not in email or len(password) < 6:
                flash("Use a username (3+ chars), valid email, and password (6+ chars).")
                return render_template("auth.html", mode="register", departments=list(DEPARTMENT_KEYWORDS))
            if not resume_text:
                flash("Please upload your resume (PDF, DOCX, or TXT) so the portal can tailor your applications.")
                return render_template("auth.html", mode="register", departments=list(DEPARTMENT_KEYWORDS))
            conn = get_db()
            # First account (or env-configured PORTAL_OWNER_EMAIL) becomes owner privately.
            user_count = conn.execute("SELECT count(*) FROM users").fetchone()[0]
            owner_email = os.environ.get("PORTAL_OWNER_EMAIL", "").strip().lower()
            is_owner = 1 if (user_count == 0 or (owner_email and email == owner_email)) else 0
            is_paid = 1 if is_owner else 0
            sheet_id = os.environ.get("OWNER_SHEET_ID", "").strip() if is_owner else ""
            try:
                account_uid = generate_account_uid()
                api_token = secrets.token_urlsafe(32)
                uid = conn.execute(
                    """INSERT INTO users
                       (username, email, password_hash, full_name, is_owner, department, resume_text, owner_sheet_id, is_paid, account_uid, api_token)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (username, email, generate_password_hash(password), full_name or username,
                     is_owner, department, resume_text, sheet_id, is_paid, account_uid, api_token),
                ).lastrowid
                conn.commit()
            except Exception:
                flash("That username or email is already registered.")
                return render_template("auth.html", mode="register", departments=list(DEPARTMENT_KEYWORDS))
            session["user_id"] = uid
            flash("Account created! Add your VTU credentials, resume, and department in Settings.")
            return redirect(url_for("settings"))
        return render_template("auth.html", mode="register", departments=list(DEPARTMENT_KEYWORDS))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            ident = request.form.get("identifier", "").strip().lower()
            password = request.form.get("password", "")
            user = get_db().execute(
                "SELECT * FROM users WHERE lower(username)=? OR lower(email)=?", (ident, ident)
            ).fetchone()
            if not user or not check_password_hash(user["password_hash"], password):
                flash("Invalid login credentials.")
                return render_template("auth.html", mode="login", departments=list(DEPARTMENT_KEYWORDS))
            session["user_id"] = user["id"]
            return redirect(url_for("dashboard"))
        return render_template("auth.html", mode="login", departments=list(DEPARTMENT_KEYWORDS))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/dashboard")
    @login_required
    def dashboard(user):
        conn = get_db()
        status_filter = request.args.get("status", "").strip()
        q = request.args.get("q", "").strip()
        clauses = ["user_id = ?"]
        params = [user["id"]]
        if status_filter:
            clauses.append("status = ?")
            params.append(status_filter)
        if q:
            clauses.append("(title LIKE ? OR company LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])
        apps = conn.execute(
            f"""SELECT * FROM applications WHERE {' AND '.join(clauses)}
                ORDER BY CASE status
                    WHEN 'Shortlisted' THEN 1
                    WHEN 'Applied' THEN 2
                    WHEN 'Under Scrutiny' THEN 3
                    WHEN 'Rejected' THEN 4
                    WHEN 'Withdrawn' THEN 5
                    WHEN 'Expired' THEN 6
                    WHEN 'Deadline Passed' THEN 7
                    ELSE 8 END,
                    applied_date DESC, id DESC""",
            params,
        ).fetchall()
        runs = conn.execute(
            "SELECT * FROM runs WHERE user_id=? ORDER BY id DESC LIMIT 8", (user["id"],)
        ).fetchall()
        pending_payments = []
        unread_admin_chats = 0
        unread_user_replies = 0
        if user["is_owner"]:
            pending_payments = conn.execute(
                "SELECT id, username, email, payment_ref FROM users WHERE is_owner=0 AND is_paid=0 AND payment_ref<>'' ORDER BY id DESC"
            ).fetchall()
            unread_admin_chats = conn.execute(
                "SELECT count(*) FROM messages WHERE sender_role='user' AND is_read=0"
            ).fetchone()[0]
        elif user["is_paid"]:
            unread_user_replies = conn.execute(
                "SELECT count(*) FROM messages WHERE user_id=? AND sender_role='admin' AND is_read=0",
                (user["id"],),
            ).fetchone()[0]
        stats = user_stats(conn, user["id"])
        return render_template(
            "dashboard.html",
            user=user,
            stats=stats,
            apps=apps,
            runs=runs,
            pending_payments=pending_payments,
            unread_admin_chats=unread_admin_chats,
            unread_user_replies=unread_user_replies,
            status_filter=status_filter,
            q=q,
        )

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings(user):
        conn = get_db()
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip() or user["username"]
            selected_depts = request.form.getlist("departments")
            department = ",".join(d.strip() for d in selected_depts if d.strip()) or "CSE"
            custom_keywords = request.form.get("custom_keywords", "").strip()
            selected_types = request.form.getlist("types")
            internship_types = ",".join(t for t in selected_types if t in {"Free", "Stipend", "Paid"}) or "Free,Stipend"
            resume_text = request.form.get("resume_text", "").strip()[:12000]
            resume_file = request.files.get("resume_file")
            if resume_file and resume_file.filename:
                try:
                    extracted = _extract_resume_upload(resume_file)
                    if extracted:
                        resume_text = extracted
                except Exception:
                    flash("Could not read uploaded resume file; kept existing resume text.")
            existing_vtu_email = (user["vtu_email"] or "").strip()
            submitted_vtu_email = request.form.get("vtu_email", "").strip()
            if existing_vtu_email:
                vtu_email = existing_vtu_email
                if submitted_vtu_email and submitted_vtu_email.casefold() != existing_vtu_email.casefold():
                    flash("Your VTU application email is locked and cannot be changed once set.")
            else:
                vtu_email = submitted_vtu_email.lower()
                if vtu_email:
                    dup = conn.execute(
                        "SELECT id FROM users WHERE LOWER(vtu_email)=? AND id<>?",
                        (vtu_email, user["id"]),
                    ).fetchone()
                    if dup:
                        flash("That VTU email is already linked to another account (one account per student).")
                        return redirect(url_for("settings"))
            vtu_password = request.form.get("vtu_password", "")
            schedule_enabled = 1 if request.form.get("schedule_enabled") == "on" else 0
            try:
                interval = max(1, min(72, int(request.form.get("schedule_interval_hours", 12))))
            except ValueError:
                interval = 12

            if vtu_password:
                enc_pw = encrypt_secret(vtu_password)
                conn.execute(
                    """UPDATE users SET full_name=?, department=?, custom_keywords=?,
                       internship_types=?, resume_text=?, vtu_email=?, vtu_password_enc=?,
                       schedule_enabled=?, schedule_interval_hours=? WHERE id=?""",
                    (full_name, department, custom_keywords, internship_types, resume_text,
                     vtu_email, enc_pw, schedule_enabled, interval, user["id"]),
                )
            else:
                conn.execute(
                    """UPDATE users SET full_name=?, department=?, custom_keywords=?,
                       internship_types=?, resume_text=?, vtu_email=?,
                       schedule_enabled=?, schedule_interval_hours=? WHERE id=?""",
                    (full_name, department, custom_keywords, internship_types, resume_text,
                     vtu_email, schedule_enabled, interval, user["id"]),
                )
            conn.commit()
            flash("Settings saved securely. Your VTU password is encrypted at rest.")
            return redirect(url_for("settings"))

        api_token = _ensure_api_token(user)
        account_uid = ensure_account_uid(conn, user)
        return render_template(
            "settings.html",
            user=user,
            api_token=api_token,
            account_uid=account_uid,
            departments=list(DEPARTMENT_KEYWORDS),
            selected_depts={d.strip() for d in (user["department"] or "").split(",") if d.strip()},
            selected_types={t.strip() for t in (user["internship_types"] or "").split(",") if t.strip()},
        )

    @app.post("/run")
    @login_required
    def trigger_run(user):
        dry_run = request.form.get("mode") == "dry_run"
        if not dry_run and not (user["is_owner"] or user["is_paid"]):
            flash("Activate your ₹99 one-time Lifetime Access to run live auto-applications.")
            return redirect(url_for("pay_page"))
        result = run_user_apply_job(get_db(), user["id"], trigger_type="manual", dry_run=dry_run)
        flash(result["summary"])
        return redirect(url_for("dashboard"))

    @app.get("/pay")
    @login_required
    def pay_page(user):
        if user["is_owner"] or user["is_paid"]:
            flash("Your account already has Lifetime Access — no further payment is required.")
            return redirect(url_for("dashboard"))
        return render_template(
            "pay.html",
            user=user,
            price_inr=LIFETIME_PRICE_INR,
            mode=payment_mode(),
            payment_page_url=payment_page_url(),
            upi_id=upi_id(),
        )

    @app.post("/pay/razorpay-order")
    @login_required
    def create_payment_order(user):
        if user["is_owner"] or user["is_paid"]:
            return jsonify({"error": "Already unlocked."}), 400
        order, err = create_razorpay_order(user["id"])
        if not order:
            return jsonify({"error": err}), 503
        key_id, _ = razorpay_creds()
        return jsonify({
            "key_id": key_id,
            "order_id": order["id"],
            "amount": order["amount"],
            "currency": order["currency"],
        })

    @app.post("/pay/verify")
    @login_required
    def verify_payment(user):
        data = request.get_json(silent=True) or {}
        order_id = str(data.get("razorpay_order_id") or "")
        payment_id = str(data.get("razorpay_payment_id") or "")
        signature = str(data.get("razorpay_signature") or "")
        if not verify_razorpay_signature(order_id, payment_id, signature):
            return jsonify({"ok": False, "error": "Invalid payment signature."}), 400
        conn = get_db()
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE users SET is_paid=1, paid_at=?, payment_id=? WHERE id=?",
            (now_utc, payment_id, user["id"]),
        )
        conn.commit()
        return jsonify({"ok": True})

    @app.post("/pay/upi-submit")
    @login_required
    def submit_upi_utr(user):
        utr = request.form.get("utr", "").strip()[:40]
        if len(utr) < 6:
            flash("Enter a valid UPI transaction reference.")
            return redirect(url_for("pay_page"))
        conn = get_db()
        conn.execute("UPDATE users SET payment_ref=? WHERE id=?", (utr, user["id"]))
        conn.commit()
        flash("Payment reference submitted! Access unlocks once verified.")
        return redirect(url_for("pay_page"))

    @app.post("/owner/approve/<int:target_uid>")
    @login_required
    def owner_approve_payment(user, target_uid):
        if not user["is_owner"]:
            abort(403)
        conn = get_db()
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE users SET is_paid=1, paid_at=? WHERE id=?", (now_utc, target_uid))
        conn.commit()
        flash("Approved lifetime access for user.")
        return redirect(url_for("dashboard"))

    @app.post("/owner/sync-sheet")
    @login_required
    def owner_sync_sheet(user):
        if not user["is_owner"]:
            abort(403)
        ok, msg = sync_owner_sheet(get_db(), user["id"])
        flash(msg if ok else f"Notice: {msg}")
        return redirect(url_for("dashboard"))

    @app.post("/owner/import-csv")
    @login_required
    def owner_import_csv(user):
        if not user["is_owner"]:
            abort(403)
        csv_path = Path(os.environ.get(
            "PORTAL_OWNER_CSV",
            str(Path.home() / "Downloads" / "vtu_internyet_tracker_2026-12-26_clean.csv"),
        ))
        added = seed_owner_from_csv(get_db(), user["id"], csv_path)
        flash(f"Imported {added} new row(s) from {csv_path.name}.")
        return redirect(url_for("dashboard"))

    @app.get("/payment-success")
    @login_required
    def payment_success(user):
        return render_template("payment_success.html", user=user)

    @app.route("/chat", methods=["GET", "POST"])
    @login_required
    def user_chat(user):
        if user["is_owner"]:
            return redirect(url_for("admin_chats"))
        if not user["is_paid"]:
            flash("Activate your ₹99 one-time Lifetime Access to chat with Admin.")
            return redirect(url_for("pay_page"))
        conn = get_db()
        if request.method == "POST":
            body = request.form.get("body", "").strip()[:2000]
            if body:
                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "INSERT INTO messages(user_id, sender_role, body, is_read, created_at) VALUES (?,?,?,?,?)",
                    (user["id"], "user", body, 0, now_utc),
                )
                conn.commit()
            return redirect(url_for("user_chat"))
        conn.execute(
            "UPDATE messages SET is_read=1 WHERE user_id=? AND sender_role='admin' AND is_read=0",
            (user["id"],),
        )
        conn.commit()
        msgs = conn.execute(
            "SELECT id, sender_role, body, created_at FROM messages WHERE user_id=? ORDER BY id ASC",
            (user["id"],),
        ).fetchall()
        return render_template("chat.html", user=user, messages=msgs, admin_mode=False, target_user=None)

    @app.get("/admin/chats")
    @login_required
    def admin_chats(user):
        if not user["is_owner"]:
            abort(403)
        conn = get_db()
        threads = conn.execute(
            """SELECT u.id, u.username, u.full_name, u.department, u.account_uid,
                      (SELECT count(*) FROM messages m WHERE m.user_id=u.id AND m.sender_role='user' AND m.is_read=0) AS unread_cnt,
                      (SELECT m.body FROM messages m WHERE m.user_id=u.id ORDER BY m.id DESC LIMIT 1) AS last_body,
                      (SELECT m.created_at FROM messages m WHERE m.user_id=u.id ORDER BY m.id DESC LIMIT 1) AS last_at
               FROM users u
               WHERE u.is_owner=0 AND u.is_paid=1
               ORDER BY unread_cnt DESC, u.id DESC"""
        ).fetchall()
        return render_template("admin_chats.html", user=user, threads=threads)

    @app.route("/admin/chat/<int:target_uid>", methods=["GET", "POST"])
    @login_required
    def admin_chat_thread(user, target_uid):
        if not user["is_owner"]:
            abort(403)
        conn = get_db()
        target = conn.execute("SELECT * FROM users WHERE id=? AND is_owner=0", (target_uid,)).fetchone()
        if not target:
            abort(404)
        if request.method == "POST":
            body = request.form.get("body", "").strip()[:2000]
            if body:
                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "INSERT INTO messages(user_id, sender_role, body, is_read, created_at) VALUES (?,?,?,?,?)",
                    (target_uid, "admin", body, 0, now_utc),
                )
                conn.commit()
            return redirect(url_for("admin_chat_thread", target_uid=target_uid))
        conn.execute(
            "UPDATE messages SET is_read=1 WHERE user_id=? AND sender_role='user' AND is_read=0",
            (target_uid,),
        )
        conn.commit()
        msgs = conn.execute(
            "SELECT id, sender_role, body, created_at FROM messages WHERE user_id=? ORDER BY id ASC",
            (target_uid,),
        ).fetchall()
        return render_template("chat.html", user=user, messages=msgs, admin_mode=True, target_user=target)

    @app.get("/api/chat/messages")
    @login_required
    def api_chat_messages(user):
        conn = get_db()
        if user["is_owner"]:
            target_uid = request.args.get("user_id", type=int)
            if not target_uid:
                return jsonify({"error": "Missing user_id"}), 400
            conn.execute(
                "UPDATE messages SET is_read=1 WHERE user_id=? AND sender_role='user' AND is_read=0",
                (target_uid,),
            )
            conn.commit()
            uid = target_uid
        else:
            if not user["is_paid"]:
                return jsonify({"error": "Payment required."}), 402
            conn.execute(
                "UPDATE messages SET is_read=1 WHERE user_id=? AND sender_role='admin' AND is_read=0",
                (user["id"],),
            )
            conn.commit()
            uid = user["id"]
        rows = conn.execute(
            "SELECT id, sender_role, body, created_at FROM messages WHERE user_id=? ORDER BY id ASC",
            (uid,),
        ).fetchall()
        return jsonify({"messages": [dict(r) for r in rows]})

    @app.get("/setup")
    @login_required
    def setup_page(user):
        if not (user["is_owner"] or user["is_paid"]):
            flash("Activate your ₹99 one-time Lifetime Access to unlock the Chrome Extension setup.")
            return redirect(url_for("pay_page"))
        conn = get_db()
        return render_template(
            "setup.html",
            user=user,
            account_uid=ensure_account_uid(conn, user),
            api_token=_ensure_api_token(user),
            portal_url=request.host_url.rstrip("/"),
        )

    @app.get("/extension/download")
    @login_required
    def download_extension(user):
        if not (user["is_owner"] or user["is_paid"]):
            return jsonify({"error": "Payment required: activate ₹99 Lifetime Access."}), 402
        ext_dir = Path(__file__).resolve().parent.parent / "chrome_extension"
        if not ext_dir.is_dir():
            abort(404)
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(ext_dir.iterdir()):
                if item.is_file():
                    zf.write(item, arcname=f"vtu_apply_helper/{item.name}")
        buf.seek(0)
        return send_file(
            buf,
            mimetype="application/zip",
            as_attachment=True,
            download_name="vtu-apply-portal-helper.zip",
        )

    def _ensure_api_token(user):
        tok = (user["api_token"] or "").strip()
        if not tok:
            tok = secrets.token_urlsafe(32)
            conn = get_db()
            conn.execute("UPDATE users SET api_token=? WHERE id=?", (tok, user["id"]))
            conn.commit()
        return tok

    def _auth_api_user(require_vtu_match=False):
        auth_hdr = request.headers.get("Authorization", "").strip()
        ext_uid = request.headers.get("X-Account-ID", "").strip().upper()
        ext_vtu_email = request.headers.get("X-VTU-Email", "").strip().lower()
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:].strip()
            if tok:
                conn = get_db()
                user = conn.execute("SELECT * FROM users WHERE api_token=?", (tok,)).fetchone()
                if not user:
                    return None, ("Unauthorized. Invalid Extension API Token.", 401)
                expected_uid = ensure_account_uid(conn, user).upper()
                if ext_uid and ext_uid != expected_uid:
                    return None, ("Account ID mismatch — possible tampering detected. Re-copy your ID & Token from Setup.", 403)
                locked_vtu = (user["vtu_email"] or "").strip().lower()
                if locked_vtu:
                    if ext_vtu_email and ext_vtu_email != locked_vtu:
                        return None, (f"VTU account mismatch — this ₹99 license is locked to {locked_vtu}.", 403)
                    if require_vtu_match and not ext_vtu_email:
                        return None, (f"VTU session email verification required (locked to {locked_vtu}).", 403)
                elif ext_vtu_email:
                    dup = conn.execute(
                        "SELECT id FROM users WHERE LOWER(vtu_email)=? AND id<>?",
                        (ext_vtu_email, user["id"]),
                    ).fetchone()
                    if dup:
                        return None, ("This VTU email is already bound to another paid account (one account per student).", 403)
                    conn.execute("UPDATE users SET vtu_email=? WHERE id=?", (ext_vtu_email, user["id"]))
                    conn.commit()
                    user = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
                return user, None
        user = current_user()
        if not user:
            return None, ("Unauthorized. Provide your Account ID and Extension API Token.", 401)
        return user, None

    @app.after_request
    def _cors_for_extension(resp):
        if request.path.startswith("/api/me/queue") or request.path.startswith("/api/me/sync-applied"):
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-Account-ID, X-VTU-Email"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return resp

    @app.get("/api/me/applications")
    @login_required
    def api_my_apps(user):
        conn = get_db()
        rows = conn.execute(
            "SELECT category,status,title,company,internship_type,stipend,applied_date,notes FROM applications WHERE user_id=? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
        return jsonify({
            "user": user["username"],
            "account_uid": ensure_account_uid(conn, user),
            "stats": user_stats(conn, user["id"]),
            "applications": [dict(r) for r in rows],
        })

    @app.route("/api/me/queue", methods=["GET", "OPTIONS"])
    def api_my_queue():
        if request.method == "OPTIONS":
            return ("", 204)
        user, err = _auth_api_user()
        if err:
            return jsonify({"error": err[0]}), err[1]
        if not (user["is_owner"] or user["is_paid"]):
            return jsonify({"error": "Payment required: activate ₹99 Lifetime Access on the portal."}), 402
        conn = get_db()
        account_uid = ensure_account_uid(conn, user)
        rows = conn.execute(
            """SELECT id, title, company, internship_type, stipend, recruiter_message, notes
               FROM applications
               WHERE user_id=? AND status='Ready to Apply'
               ORDER BY id ASC LIMIT 100""",
            (user["id"],),
        ).fetchall()
        queue = [
            {
                "id": r["id"],
                "title": r["title"],
                "company": r["company"],
                "internship_type": r["internship_type"],
                "stipend": r["stipend"],
                "url": r["notes"] if (r["notes"] or "").startswith("https://") else "https://vtu.internyet.in/internships",
                "message": r["recruiter_message"] or "",
            }
            for r in rows
        ]
        return jsonify({
            "user": user["username"],
            "account_uid": account_uid,
            "vtu_email": (user["vtu_email"] or "").strip().lower(),
            "department": user["department"],
            "internship_types": user["internship_types"],
            "has_resume": bool((user["resume_text"] or "").strip()),
            "count": len(queue),
            "queue": queue,
        })

    @app.route("/api/me/queue/<int:app_id>/mark", methods=["POST", "OPTIONS"])
    def api_mark_queue_item(app_id):
        if request.method == "OPTIONS":
            return ("", 204)
        user, err = _auth_api_user(require_vtu_match=True)
        if err:
            return jsonify({"error": err[0]}), err[1]
        if not (user["is_owner"] or user["is_paid"]):
            return jsonify({"error": "Payment required."}), 402
        data = request.get_json(silent=True) or {}
        new_status = str(data.get("status") or "Applied").strip()
        allowed = {"Applied", "Withdrawn", "Company Full", "Deadline Passed", "Under Scrutiny", "Skipped"}
        if new_status not in allowed:
            return jsonify({"error": "Invalid status."}), 400
        conn = get_db()
        cur = conn.execute(
            "UPDATE applications SET status=?, applied_date=? WHERE id=? AND user_id=?",
            (new_status, datetime.now(timezone.utc).strftime("%Y-%m-%d"), app_id, user["id"]),
        )
        conn.commit()
        if not cur.rowcount:
            return jsonify({"error": "Queue item not found."}), 404
        if user["is_owner"]:
            sync_owner_sheet(conn, user["id"])
        return jsonify({"ok": True, "id": app_id, "status": new_status})

    @app.route("/api/me/sync-applied", methods=["POST", "OPTIONS"])
    def api_sync_applied():
        """Accept applied/history rows read from the user's OWN logged-in VTU tab and store them on their dashboard."""
        if request.method == "OPTIONS":
            return ("", 204)
        user, err = _auth_api_user(require_vtu_match=True)
        if err:
            return jsonify({"error": err[0]}), err[1]
        if not (user["is_owner"] or user["is_paid"]):
            return jsonify({"error": "Payment required."}), 402
        data = request.get_json(silent=True) or {}
        items = data.get("applications")
        if not isinstance(items, list):
            return jsonify({"error": "Expected applications list."}), 400
        allowed_statuses = {
            "Applied", "Shortlisted", "Rejected", "Withdrawn", "Expired",
            "Under Scrutiny", "Company Full", "Deadline Passed",
        }
        conn = get_db()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        synced = 0
        for row in items[:250]:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()[:200]
            company = str(row.get("company") or "").strip()[:200]
            if not title or not company:
                continue
            st = str(row.get("status") or "Applied").strip()
            if st not in allowed_statuses:
                st = "Applied"
            itype = str(row.get("internship_type") or "").strip()[:40]
            stipend = str(row.get("stipend") or "").strip()[:40]
            applied_date = str(row.get("applied_date") or today).strip()[:20]
            key = normalize_key(title, company)
            conn.execute(
                """INSERT OR REPLACE INTO applications
                   (user_id, internship_key, category, status, source, title, company,
                    internship_type, stipend, fee, applied_date, recruiter_message, notes)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    user["id"], key, "APPLICATION", st, "Chrome Extension Sync",
                    title, company, itype, stipend, "", applied_date, "", "",
                ),
            )
            synced += 1
        conn.commit()
        if user["is_owner"] and synced:
            sync_owner_sheet(conn, user["id"])
        return jsonify({"ok": True, "synced": synced})

    @app.post("/settings/rotate-token")
    @login_required
    def rotate_api_token(user):
        tok = secrets.token_urlsafe(32)
        conn = get_db()
        conn.execute("UPDATE users SET api_token=? WHERE id=?", (tok, user["id"]))
        conn.commit()
        flash("Generated a new Extension API Token. Update it in your Chrome Extension popup.")
        return redirect(url_for("settings"))

    return app
