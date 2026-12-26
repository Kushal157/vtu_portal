"""Automated tests verifying multi-user isolation, owner-only Sheet sync, encryption, and VTU apply runner."""
from io import BytesIO
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch
import unittest

from portal import create_app
from portal.db import decrypt_secret, get_db, seed_owner_from_csv
from portal.sheets_sync import sync_owner_sheet
from portal.vtu_client import matches_department, run_user_apply_job, tailor_recruiter_message


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_portal.sqlite3"
        self.app = create_app({
            "DATABASE": self.db_path,
            "TESTING": True,
            "START_SCHEDULER": False,
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _register(self, username, email, password, full_name, dept="CSE", resume_bytes=b"Python AI ML project experience with PyTorch and FastAPI."):
        return self.client.post("/register", data={
            "username": username,
            "email": email,
            "password": password,
            "full_name": full_name,
            "department": dept,
            "resume_file": (BytesIO(resume_bytes), "resume.txt"),
        }, content_type="multipart/form-data", follow_redirects=True)

    def test_multi_user_isolation_and_owner_only_sheets(self):
        # 1. Owner registers first (Sheet ID comes strictly from env var, never hardcoded in code)
        with patch.dict(os.environ, {"OWNER_SHEET_ID": "test-sheet-id"}):
            r1 = self._register("kushal", "kushal.1si24ci401@vtu.ac.in", "secret123", "Kushal N", "AI/ML")
        self.assertEqual(r1.status_code, 200)
        self.client.post("/settings", data={
            "full_name": "Kushal N",
            "departments": ["CSE", "AI/ML"],
            "types": ["Free", "Stipend"],
            "vtu_email": "kushal.1si24ci401@vtu.ac.in",
            "vtu_password": "vtu_pw_value",
            "resume_text": "Built automated LLM evaluation frameworks in Python and PyTorch.",
            "schedule_enabled": "on",
            "schedule_interval_hours": "6",
        })

        # Seed owner's tracker CSV if present locally
        csv_path = Path.home() / "Downloads" / "vtu_internyet_tracker_2026-12-26_clean.csv"
        with self.app.app_context():
            conn = get_db()
            if csv_path.exists():
                added = seed_owner_from_csv(conn, 1, csv_path)
                self.assertGreater(added, 150)
            row = conn.execute("SELECT is_owner, vtu_password_enc FROM users WHERE id=1").fetchone()
            self.assertEqual(row["is_owner"], 1)
            self.assertEqual(decrypt_secret(row["vtu_password_enc"]), "vtu_pw_value")

        owner_dash = self.client.get("/dashboard")
        self.assertIn(b"Sync My Google Sheet", owner_dash.data)
        self.assertIn(b"Open VTU Internship Tracker", owner_dash.data)

        # Verify no personal name/email leaks on public login/register pages
        self.client.post("/logout")
        for pub in ("/login", "/register"):
            html = self.client.get(pub).data.decode("utf-8").casefold()
            self.assertNotIn("kushal", html)
            self.assertNotIn("1si24ci401", html)

        # 2. Friend logs in as separate account
        self._register("friend1", "friend1@vtu.ac.in", "friend123", "Asha R", "ECE")
        friend_dash = self.client.get("/dashboard")
        self.assertEqual(friend_dash.status_code, 200)
        self.assertNotIn(b"Sync My Google Sheet", friend_dash.data)
        self.assertNotIn(b"Open VTU Internship Tracker", friend_dash.data)
        self.assertNotIn(b"Rooman Technologies", friend_dash.data)
        # Friend cannot trigger owner sheet sync via HTTP or function call
        self.assertEqual(self.client.post("/owner/sync-sheet").status_code, 403)
        self.assertEqual(self.client.post("/owner/import-csv").status_code, 403)
        with self.app.app_context():
            ok, msg = sync_owner_sheet(get_db(), 2)
            self.assertFalse(ok)
            self.assertIn("restricted", msg.casefold())

    def test_department_matching_and_tailoring(self):
        self.assertTrue(matches_department("AI/ML Research Intern", "PyTorch NLP", "AI/ML"))
        self.assertFalse(matches_department("Site Engineer Construction", "Concrete beams", "CSE,AI/ML"))
        self.assertTrue(matches_department("Embedded Firmware Intern", "MCU STM32", "ECE"))
        msg = tailor_recruiter_message(
            "Kushal N", "CSE,AI/ML",
            "Built real-time edge fraud detection engine in Python.\nCompleted diploma with 9.39 CGPA.",
            "Edge ML Intern", "Acme AI",
        )
        self.assertIn("Acme AI", msg)
        self.assertIn("Kushal N", msg)
        self.assertIn("fraud detection", msg)

    def test_mocked_apply_job_skips_paid_and_respects_caps(self):
        self._register("student", "student@vtu.ac.in", "pass1234", "Student One", "CSE")
        self.client.post("/settings", data={
            "full_name": "Student One",
            "departments": ["CSE", "AI/ML"],
            "types": ["Free", "Stipend"],
            "vtu_email": "student@vtu.ac.in",
            "vtu_password": "pw",
            "resume_text": "Python backend developer using FastAPI and PostgreSQL.",
        })
        fake_session = MagicMock()
        fake_session.headers = {}

        def fake_post(url, json=None, timeout=20):
            resp = MagicMock()
            if "login" in url:
                resp.status_code = 200
                resp.text = "{}"
                resp.json.return_value = {"token": "tok123"}
            else:
                iid = (json or {}).get("internshipId")
                if iid == 1:
                    resp.status_code = 201
                    resp.json.return_value = {"message": "Applied OK"}
                elif iid == 2:
                    resp.status_code = 403
                    resp.json.return_value = {"message": "Under scrutiny"}
                else:
                    resp.status_code = 400
                    resp.json.return_value = {"code": "MAX_APPLICATION_LIMIT_REACHED", "message": "Max limit"}
            return resp

        def fake_get(url, timeout=20):
            resp = MagicMock()
            resp.status_code = 200
            if "Stipend" in url:
                resp.json.return_value = {"data": [
                    {"id": 1, "title": "Python Backend Intern", "companyName": "OpenTech", "internshipType": "Stipend", "stipend": "10000"},
                    {"id": 2, "title": "AI Intern", "companyName": "ScrutinyCo", "internshipType": "Stipend", "stipend": "8000"},
                    {"id": 9, "title": "Civil Site Intern", "companyName": "BuildCo", "internshipType": "Stipend", "stipend": "5000"},
                ]}
            else:
                resp.json.return_value = {"data": [
                    {"id": 3, "title": "ML Intern", "companyName": "FullCo", "internshipType": "Free"},
                    {"id": 4, "title": "Paid Bootcamp", "companyName": "FeeCo", "internshipType": "Free", "fee": "4999"},
                ]}
            return resp

        fake_session.post.side_effect = fake_post
        fake_session.get.side_effect = fake_get

        with self.app.app_context(), patch("portal.vtu_client.time.sleep"):
            conn = get_db()
            res = run_user_apply_job(conn, 1, trigger_type="manual", api_session=fake_session)
            self.assertEqual(res["applied"], 1)
            self.assertEqual(res["full"], 2)  # Under Scrutiny + Company Full
            statuses = {r["company"]: r["status"] for r in conn.execute("SELECT company, status FROM applications WHERE user_id=1").fetchall()}
            self.assertEqual(statuses["OpenTech"], "Applied")
            self.assertEqual(statuses["ScrutinyCo"], "Under Scrutiny")
            self.assertEqual(statuses["FullCo"], "Company Full")
            self.assertNotIn("BuildCo", statuses)
            self.assertNotIn("FeeCo", statuses)

    def test_payment_gate_razorpay_hmac_and_upi_approval(self):
        import hashlib
        import hmac

        # Owner registers first -> automatically paid, /pay redirects cleanly
        self._register("owner", "owner@vtu.ac.in", "owner123", "Owner User", "CSE")
        owner_pay = self.client.get("/pay", follow_redirects=True)
        self.assertEqual(owner_pay.status_code, 200)
        self.assertIn(b"already has Lifetime Access", owner_pay.data)

        # Friend registers -> unpaid, redirected to /pay on live run, direct runner blocked
        self.client.post("/logout")
        self._register("student2", "student2@vtu.ac.in", "stud1234", "Student Two", "CSE")
        with self.app.app_context():
            blocked = run_user_apply_job(get_db(), 2, trigger_type="manual")
            self.assertEqual(blocked["status"], "payment_required")
            self.assertEqual(blocked["applied"], 0)
        res_run = self.client.post("/run", follow_redirects=False)
        self.assertEqual(res_run.status_code, 302)
        self.assertIn("/pay", res_run.headers["Location"])
        unpaid_dash = self.client.get("/dashboard")
        self.assertIn(b"Unlock", unpaid_dash.data)

        # VTU email lock: once saved, it cannot be changed
        self.client.post("/settings", data={
            "full_name": "Student Two",
            "departments": ["CSE"],
            "types": ["Free", "Stipend"],
            "vtu_email": "locked@vtu.ac.in",
            "vtu_password": "pw",
            "resume_text": "Python developer.",
        })
        tamper = self.client.post("/settings", data={
            "full_name": "Student Two",
            "departments": ["CSE"],
            "types": ["Free", "Stipend"],
            "vtu_email": "other@vtu.ac.in",
            "resume_text": "Python developer.",
        }, follow_redirects=True)
        self.assertIn(b"locked and cannot be changed", tamper.data)
        self.assertIn(b"readonly", tamper.data)
        with self.app.app_context():
            row = get_db().execute("SELECT vtu_email FROM users WHERE id=2").fetchone()
            self.assertEqual(row["vtu_email"], "locked@vtu.ac.in")

        # Razorpay HMAC verification rejects forged signature, accepts valid signature
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "rzp_test_123", "RAZORPAY_KEY_SECRET": "test_secret_xyz"}):
            bad = self.client.post("/pay/verify", json={
                "razorpay_order_id": "order_1",
                "razorpay_payment_id": "pay_1",
                "razorpay_signature": "forged",
            })
            self.assertEqual(bad.status_code, 400)
            valid_sig = hmac.new(b"test_secret_xyz", b"order_1|pay_1", hashlib.sha256).hexdigest()
            good = self.client.post("/pay/verify", json={
                "razorpay_order_id": "order_1",
                "razorpay_payment_id": "pay_1",
                "razorpay_signature": valid_sig,
            })
            self.assertEqual(good.status_code, 200)
            self.assertTrue(good.get_json()["ok"])

        # After payment confirmed, /pay never asks again and dashboard shows Check & Apply Now
        after_pay = self.client.get("/pay", follow_redirects=True)
        self.assertIn(b"no further payment is required", after_pay.data)
        paid_dash = self.client.get("/dashboard")
        self.assertIn(b"Check &amp; Apply Now", paid_dash.data)
        self.assertNotIn(b"Unlock", paid_dash.data)

    def test_postgres_sql_translator(self):
        from portal.db import _translate_sql_to_pg

        s1, ret1 = _translate_sql_to_pg("INSERT INTO users(username, email) VALUES (?, ?)")
        self.assertIn("%s", s1)
        self.assertTrue(ret1)
        self.assertTrue(s1.endswith("RETURNING id"))

        s2, ret2 = _translate_sql_to_pg("INSERT OR IGNORE INTO applications(user_id, internship_key) VALUES (?, ?)")
        self.assertIn("ON CONFLICT (user_id, internship_key) DO NOTHING", s2)
        self.assertFalse(ret2)

        s3, ret3 = _translate_sql_to_pg("INSERT OR REPLACE INTO applications(user_id, internship_key) VALUES (?, ?)")
        self.assertIn("DO UPDATE SET", s3)
        self.assertFalse(ret3)

        s4, _ = _translate_sql_to_pg("SELECT * FROM applications WHERE title LIKE ?")
        self.assertIn("ILIKE", s4)


if __name__ == "__main__":
    unittest.main()
