"""VTU InternYet API client, department matcher, and resume-grounded message tailor."""
from datetime import date, datetime, timezone
import os
import re
import time

import requests

from .db import decrypt_secret, normalize_key
from .sheets_sync import sync_owner_sheet

API_BASE = "https://vtuapi.internyet.in"

DEPARTMENT_KEYWORDS = {
    "CSE": [
        "computer science", "cse", "software", "python", "java", "c++", "backend",
        "front-end", "frontend", "full stack", "fullstack", "full-stack", "web",
        "api", "cloud", "devops", "database", "sql", "react", "node", "django",
        "flask", "fastapi", "testing", "automation", "developer", "sde", "it ",
    ],
    "AI/ML": [
        "ai", "ml", "ai/ml", "aiml", "artificial intelligence", "machine learning",
        "deep learning", "nlp", "llm", "genai", "gen ai", "generative ai",
        "agentic", "computer vision", "pytorch", "tensorflow", "data science",
        "data analytics", "rag", "neural", "transformer",
    ],
    "ISE": [
        "information science", "ise", "software", "full stack", "web", "backend",
        "data", "analytics", "cloud", "devops", "cyber", "python", "java", "developer",
    ],
    "Data Science": [
        "data science", "data analytics", "data engineer", "analytics", "pandas",
        "numpy", "sql", "power bi", "tableau", "statistics", "machine learning", "python", "etl",
    ],
    "Cyber Security": [
        "cyber", "security", "penetration", "pentest", "ethical hacking", "soc",
        "vulnerability", "network security", "infosec", "siem", "cryptography",
    ],
    "Web / Full Stack": [
        "full stack", "fullstack", "full-stack", "web", "react", "next.js", "nextjs",
        "node", "mern", "django", "flask", "fastapi", "javascript", "typescript",
        "html", "css", "frontend", "front-end", "backend", "back-end",
    ],
    "ECE": [
        "electronics", "ece", "embedded", "vlsi", "fpga", "iot", "iiot", "firmware",
        "hardware", "pcb", "microcontroller", "mcu", "signal processing", "dsp",
        "wireless", "communication", "robotics",
    ],
    "EEE": [
        "electrical", "eee", "power", "embedded", "iot", "automation", "plc",
        "scada", "ev", "electric vehicle", "battery", "control system", "robotics",
    ],
    "Embedded / IoT": [
        "embedded", "iot", "iiot", "firmware", "hardware", "robotics", "linux bsp",
        "microcontroller", "mcu", "fpga", "arduino", "esp32", "raspberry", "automation",
    ],
    "Mechanical": [
        "mechanical", "cad", "solidworks", "autocad", "catia", "ansys", "fea",
        "cfd", "manufacturing", "thermal", "design", "robotics", "mechatronics", "automotive",
    ],
    "Civil": [
        "civil", "structural", "construction", "autocad", "revit", "bim",
        "surveying", "geotechnical", "transportation", "site engineer", "concrete",
    ],
}

SKIP_STATUSES = {
    "Applied", "Shortlisted", "Rejected", "Withdrawn", "Expired",
    "Under Scrutiny", "Company Full", "LIMIT_REACHED", "Deadline Passed",
}


def allowed_types_set(types_csv):
    vals = {t.strip().casefold() for t in (types_csv or "Free,Stipend").split(",") if t.strip()}
    return vals or {"free", "stipend"}


def matches_department(title, description, department, custom_keywords=""):
    """Check whether an internship matches the user's selected department or custom keywords."""
    text = f" {title or ''} {description or ''} ".casefold()
    depts = [d.strip() for d in (department or "CSE").split(",") if d.strip()]
    kws = []
    for d in depts:
        kws.extend(DEPARTMENT_KEYWORDS.get(d, [d.casefold()]))
    if custom_keywords:
        kws.extend(k.strip().casefold() for k in custom_keywords.split(",") if k.strip())
    for kw in kws:
        if len(kw) <= 3:
            if re.search(rf"\b{re.escape(kw)}\b", text):
                return True
        elif kw in text:
            return True
    return False


def _polish_with_optional_llm(name, dept, role, comp, resume_text, description=""):
    """Optional cloud free-tier LLM (Google AI Studio GEMINI_API_KEY or OpenAI-compatible PORTAL_LLM_*) to polish messages."""
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    url = os.environ.get("PORTAL_LLM_URL", "").strip()
    api_key = os.environ.get("PORTAL_LLM_KEY", "").strip()
    model = os.environ.get("PORTAL_LLM_MODEL", "").strip()
    if gemini_key and not api_key:
        url = "https://generativelanguage.googleapis.com/v1beta/openai"
        api_key = gemini_key
        model = model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    if not url or not api_key or not model:
        return None
    endpoint = url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = (endpoint if endpoint.endswith("/v1") else endpoint + "/v1") + "/chat/completions"
    desc_excerpt = re.sub(r"\s+", " ", (description or "")).strip()[:600]
    prompt = (
        f"Write a unique, genuine 2-3 sentence internship application message to {comp} for the {role} role "
        f"from {name} ({dept}). Connect the specific skills/focus from the role description to matching facts "
        f"from the resume excerpt. Vary your phrasing naturally; never invent skills or numbers.\n\n"
        f"Role Description:\n{desc_excerpt or role}\n\n"
        f"Resume:\n{(resume_text or '')[:2200]}"
    )
    try:
        resp = requests.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.35,
                "max_tokens": 200,
            },
            timeout=12,
        )
        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"].strip()
            if 30 <= len(content) <= 700:
                return content
    except Exception:
        return None
    return None


def tailor_recruiter_message(full_name, department, resume_text, title, company, description=""):
    """Build a concise, genuine, role-and-company-specific recruiter message grounded in the user's resume."""
    name = (full_name or "Applicant").strip()
    dept = (department or "Engineering").strip()
    role = (title or "this internship").strip()
    comp = (company or "your team").strip()

    ai_msg = _polish_with_optional_llm(name, dept, role, comp, resume_text, description=description)
    if ai_msg:
        return ai_msg[:650]

    target_tokens = set(re.findall(r"[a-z0-9+#]{2,}", f"{role} {description}".casefold()))
    lines = [
        ln.strip(" •-*") for ln in (resume_text or "").splitlines()
        if 20 <= len(ln.strip()) <= 240
    ]
    ranked = []
    for idx, ln in enumerate(lines):
        ln_tokens = set(re.findall(r"[a-z0-9+#]{2,}", ln.casefold()))
        overlap = len(target_tokens & ln_tokens)
        ranked.append((overlap, -idx, ln))
    ranked.sort(reverse=True)
    highlights = [ln for _ov, _neg_idx, ln in ranked[:2]]

    openers = [
        f"Hello {comp} Team, I'm {name} ({dept}), reaching out regarding the {role} opening.",
        f"Dear {comp} Hiring Team, I am {name} from {dept} and would love to be considered for {role}.",
        f"Hi {comp} Team — as a {dept} student, I'm excited to apply for your {role} internship.",
    ]
    opener = openers[sum(ord(ch) for ch in f"{comp}:{role}") % len(openers)]

    if highlights:
        detail = " ".join(h.rstrip(".") + "." for h in highlights)
        msg = f"{opener} My hands-on background aligns closely with this role: {detail} Looking forward to contributing to {comp}."
    else:
        msg = (
            f"{opener} I bring practical project and coursework experience aligned with {role} "
            f"and would value the chance to contribute to {comp}."
        )
    return msg[:650]


def _extract_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "internships", "items", "results", "records"):
            val = payload.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for sub in ("internships", "items", "data", "results"):
                    if isinstance(val.get(sub), list):
                        return val[sub]
    return []


def _item_fee(item):
    for key in ("fee", "fees", "registration_fee", "amount"):
        val = item.get(key)
        if val not in (None, "", "0", 0, "Free", "free"):
            try:
                if float(re.sub(r"[^\d.]", "", str(val)) or 0) > 0:
                    return str(val)
            except ValueError:
                return str(val)
    return ""


def _item_type(item):
    raw = str(item.get("internshipType") or item.get("internship_type") or item.get("type") or "").strip()
    if raw:
        return raw
    if _item_fee(item):
        return "Paid"
    stipend = str(item.get("stipend") or "").strip()
    if stipend and stipend not in ("0", "None", "N/A"):
        return "Stipend"
    return "Free"


def _login_vtu(session, email, password):
    """Attempt standard login against VTU InternYet API. Stops cleanly on CAPTCHA/OTP/401."""
    login_paths = (
        f"{API_BASE}/api/v2/auth/login",
        f"{API_BASE}/api/v2/student/login",
    )
    last_err = "Could not authenticate with vtuapi.internyet.in."
    for url in login_paths:
        try:
            resp = session.post(url, json={"email": email, "password": password}, timeout=20)
        except requests.RequestException as exc:
            last_err = f"Network error reaching VTU portal: {exc}"
            continue
        text_low = (resp.text or "").casefold()
        if any(cue in text_low for cue in ("captcha", "recaptcha", "turnstile", "otp", "verify you are human")):
            return None, "Login requires CAPTCHA/OTP verification. Please log in directly on vtu.internyet.in."
        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                data = {}
            token = (
                data.get("token")
                or data.get("access_token")
                or (data.get("data") or {}).get("token")
                or (data.get("data") or {}).get("access_token")
            )
            if token:
                session.headers["Authorization"] = f"Bearer {token}"
            return token or "cookie", ""
        if resp.status_code in (401, 403):
            return None, f"VTU login rejected (HTTP {resp.status_code}). Check your VTU email and password in Settings."
        last_err = f"VTU login endpoint returned HTTP {resp.status_code}."
    return None, last_err


def _fetch_internships(session, internship_type, max_pages=4):
    """Fetch live public listings from VTU InternYet using the verified v2 endpoint."""
    collected = []
    for page in range(1, max_pages + 1):
        url = f"{API_BASE}/api/v2/internships?internship_type={internship_type}&sort_by=latest&page={page}"
        try:
            resp = session.get(url, timeout=20)
            if resp.status_code == 429:
                return collected, "Rate-limited by VTU API (HTTP 429)."
            if resp.status_code != 200:
                if page == 1:
                    return [], f"VTU catalog returned HTTP {resp.status_code}."
                break
            payload = resp.json()
            items = _extract_list(payload)
            if not items:
                break
            collected.extend(items)
            meta = (payload.get("meta") or {}).get("pagination") or {}
            if not meta.get("has_more"):
                break
            time.sleep(0.25)
        except (requests.RequestException, ValueError) as exc:
            if page == 1:
                return [], f"Unable to reach VTU catalog: {exc}"
            break
    return collected, ""


def _submit_application(session, item, message):
    iid = item.get("id") or item.get("internship_id") or item.get("_id")
    url = f"{API_BASE}/api/v2/student/internship/applications"
    payload = {
        "internshipId": iid,
        "internship_id": iid,
        "message": message,
        "coverLetter": message,
    }
    try:
        resp = session.post(url, json=payload, timeout=20)
    except requests.RequestException as exc:
        return "Error", f"Network error: {exc}", True

    code = resp.status_code
    try:
        body = resp.json()
    except ValueError:
        body = {"message": (resp.text or "")[:180]}
    err_code = str(body.get("code") or body.get("error") or "").upper()
    msg = str(body.get("message") or "").strip()[:200]

    if code in (200, 201):
        return "Applied", msg or "Submitted successfully", False
    if code == 403:
        return "Under Scrutiny", msg or "HTTP 403 (saved; do not retry)", False
    if "MAX_APPLICATION_LIMIT_REACHED" in err_code or "maximum limit" in msg.casefold():
        return "Company Full", msg or "MAX_APPLICATION_LIMIT_REACHED", False
    if "DEADLINE" in err_code or "deadline" in msg.casefold():
        return "Deadline Passed", msg or "DEADLINE_PASSED", False
    if "ALREADY" in err_code or "already applied" in msg.casefold():
        return "Applied", msg or "Already applied", False
    if code == 429 or "captcha" in msg.casefold():
        return "Error", msg or f"Stopped due to HTTP {code}", True
    return "Error", f"HTTP {code}: {msg}", False


def run_user_apply_job(conn, user_id, *, trigger_type="manual", dry_run=False, max_apply=25, api_session=None):
    """Discover live matching VTU internships & prepare tailored recruiter messages.

    VTU InternYet protects `/api/v2/auth/login` with Cloudflare Turnstile and
    `POST /api/v2/student/internship/applications` with browser-bound ES256
    `X-Session-Proof`, so headless cloud servers cannot bypass those gates.
    Instead, this syncs live public listings (`GET /api/v2/internships`),
    filters strictly by each user's department + Free/Stipend rules + history,
    and saves tailored messages ready for 1-click browser submission.
    """
    user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        return {"ok": False, "summary": "User not found."}

    if not dry_run and not (user["is_owner"] or user["is_paid"]):
        return {
            "ok": False,
            "status": "payment_required",
            "checked": 0,
            "applied": 0,
            "skipped": 0,
            "full": 0,
            "errors": 0,
            "summary": "Payment required: activate ₹99 one-time Lifetime Access before starting live sync.",
        }

    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    run_id = conn.execute(
        "INSERT INTO runs(user_id, trigger_type, status, started_at) VALUES (?,?,?,?)",
        (user_id, "dry_run" if dry_run else trigger_type, "running", started_at),
    ).lastrowid
    conn.commit()

    def _finish(status, summary, checked=0, applied=0, skipped=0, full=0, errors=0):
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """UPDATE runs SET status=?, checked_count=?, applied_count=?, skipped_count=?,
               full_count=?, error_count=?, summary=?, finished_at=? WHERE id=?""",
            (status, checked, applied, skipped, full, errors, summary, now_utc, run_id),
        )
        conn.execute("UPDATE users SET last_run_at=? WHERE id=?", (now_utc, user_id))
        conn.commit()
        return {
            "ok": status in ("completed", "dry_run"),
            "run_id": run_id,
            "status": status,
            "checked": checked,
            "applied": applied,
            "skipped": skipped,
            "full": full,
            "errors": errors,
            "summary": summary,
        }

    session = api_session or requests.Session()
    session.headers.setdefault("Accept", "application/json")
    session.headers.setdefault("User-Agent", "Mozilla/5.0")

    existing_rows = conn.execute(
        "SELECT internship_key, status FROM applications WHERE user_id=?", (user_id,)
    ).fetchall()
    seen_keys = {r["internship_key"]: r["status"] for r in existing_rows}

    allowed = allowed_types_set(user["internship_types"])
    fetch_types = [t for t in ("Stipend", "Free") if t.casefold() in allowed]
    if "paid" in allowed:
        fetch_types.append("Paid")

    catalog = []
    fetch_errors = []
    for ftype in fetch_types:
        items, err = _fetch_internships(session, ftype)
        if err:
            fetch_errors.append(err)
        catalog.extend(items)

    if not catalog and fetch_errors:
        return _finish("failed", " | ".join(fetch_errors), errors=len(fetch_errors))

    checked = matched_new = skipped = full = errors = 0
    today = date.today().isoformat()
    skip_all = SKIP_STATUSES | {"Ready to Apply"}

    for item in catalog:
        title = str(item.get("title") or item.get("role") or item.get("name") or "").strip()
        raw_comp = item.get("company")
        if isinstance(raw_comp, dict):
            if raw_comp.get("is_under_scrutiny") or raw_comp.get("is_application_enabled") is False:
                skipped += 1
                continue
        deadline = str(item.get("deadline") or item.get("expire_date") or "").strip()[:10]
        if deadline and re.match(r"^\d{4}-\d{2}-\d{2}$", deadline) and deadline < today:
            skipped += 1
            continue
        company = str(
            item.get("companyName")
            or (raw_comp.get("name") if isinstance(raw_comp, dict) else raw_comp)
            or ""
        ).strip()
        if not title or not company:
            continue
        desc = str(item.get("description") or item.get("skills") or "")
        fee = _item_fee(item)
        itype = _item_type(item)
        stipend = str(item.get("stipend") or "").strip()
        if stipend in ("0", "None", "null"):
            stipend = ""
        slug = str(item.get("slug") or "").strip()
        link = f"https://vtu.internyet.in/internships/{slug}" if slug else "https://vtu.internyet.in/internships"

        if itype.casefold() not in allowed or (fee and "paid" not in allowed):
            skipped += 1
            continue
        if not matches_department(title, desc, user["department"], user["custom_keywords"]):
            skipped += 1
            continue

        key = normalize_key(title, company)
        if seen_keys.get(key) in skip_all:
            skipped += 1
            continue

        checked += 1
        if dry_run:
            skipped += 1
            continue

        if matched_new >= max_apply:
            break

        message = tailor_recruiter_message(
            user["full_name"] or user["username"],
            user["department"],
            user["resume_text"],
            title,
            company,
            description=desc,
        )
        seen_keys[key] = "Ready to Apply"
        conn.execute(
            """INSERT OR REPLACE INTO applications
               (user_id, internship_key, category, status, source, title, company,
                internship_type, stipend, fee, applied_date, recruiter_message, notes)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                user_id, key, "DISCOVERED", "Ready to Apply", f"Live Sync ({trigger_type})",
                title, company, itype, stipend, fee, today, message, link,
            ),
        )
        conn.commit()
        matched_new += 1

    sheet_note = ""
    if not dry_run and user["is_owner"]:
        ok, msg = sync_owner_sheet(conn, user_id)
        sheet_note = f" | Sheet: {msg}"

    mode_label = "Dry run" if dry_run else "Live sync complete"
    if dry_run:
        summary = f"{mode_label}: scanned {len(catalog)} live VTU listings, found {checked} new matching roles for {user['department']} (skipped={skipped})."
    else:
        summary = (
            f"{mode_label}: scanned {len(catalog)} live VTU listings, saved {matched_new} new matching roles "
            f"with tailored messages (skipped={skipped}). VTU requires browser Turnstile/session proof for final Submit — "
            f"open any row to paste & submit.{sheet_note}"
        )
    return _finish("dry_run" if dry_run else "completed", summary, checked, matched_new, skipped, full, errors)
