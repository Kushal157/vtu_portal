"""OWNER-ONLY Google Sheets sync (cloud `gspread` service account first, local `gsheets` CLI fallback).

Non-owner (friend) accounts are strictly blocked from ever reading or writing
to the owner's spreadsheet.
"""
import csv
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def _sync_with_gspread(sheet_id, values):
    """Sync directly from a cloud server (no laptop required) using GOOGLE_SERVICE_ACCOUNT_JSON."""
    raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_json:
        return None
    try:
        import gspread
        creds = json.loads(raw_json)
        gc = gspread.service_account_from_dict(creds)
        sh = gc.open_by_key(sheet_id)
        ws = sh.sheet1
        ws.clear()
        ws.update("A1", values, value_input_option="USER_ENTERED")
        return True, f"Synced {len(values) - 1} owner rows to Google Sheets (cloud gspread)."
    except Exception as exc:
        return False, f"Cloud gspread sync error: {exc}"


def sync_owner_sheet(conn, user_id):
    """Sync ONLY the owner account's applications to the owner's Google Sheet.

    Returns (ok: bool, message: str).
    """
    user = conn.execute(
        "SELECT id, is_owner, owner_sheet_id FROM users WHERE id=?", (user_id,)
    ).fetchone()
    if not user or not user["is_owner"]:
        return False, "Skipped: Google Sheets sync is strictly restricted to the owner account."
    sheet_id = (user["owner_sheet_id"] or "").strip()
    if not sheet_id:
        return False, "No owner Google Sheet ID configured."

    rows = conn.execute(
        """SELECT category, status, source, title, company, internship_type,
                  stipend, fee, applied_date, notes
           FROM applications
           WHERE user_id=?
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
        (user_id,),
    ).fetchall()

    header = ["Category", "Status", "Source", "Title", "Company", "Type", "Stipend", "Fee", "Applied_Date", "Notes"]
    values = [header] + [
        [
            r["category"], r["status"], r["source"], r["title"], r["company"],
            r["internship_type"], r["stipend"], r["fee"], r["applied_date"], r["notes"],
        ]
        for r in rows
    ]

    cloud_res = _sync_with_gspread(sheet_id, values)
    if cloud_res is not None:
        return cloud_res

    if not shutil.which("gsheets"):
        return False, "Set GOOGLE_SERVICE_ACCOUNT_JSON (for cloud) or install gsheets CLI (for local)."

    with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8-sig", newline="", delete=False) as tf:
        tmp_path = Path(tf.name)
        writer = csv.writer(tf)
        writer.writerows(values)

    try:
        res = subprocess.run(
            ["gsheets", "mutate", "import-csv", sheet_id, str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "gsheets failed").strip()[:180]
            return False, f"Sheet sync failed: {err}"
        return True, f"Synced {len(rows)} owner rows to Google Sheets."
    except Exception as exc:
        return False, f"Sheet sync error: {exc}"
    finally:
        tmp_path.unlink(missing_ok=True)
