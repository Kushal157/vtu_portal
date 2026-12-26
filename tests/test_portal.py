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

        def fake_get(url, timeout=20):
            resp = MagicMock()
            resp.status_code = 200
            if "internship_type=Stipend" in url:
                resp.json.return_value = {
                    "data": [
                        {"id": 1, "title": "Python Backend Intern", "slug": "python-backend-1", "company": "OpenTech", "type": "Stipend", "stipend": "10000", "fee": 0},
                        {"id": 9, "title": "Civil Site Intern", "slug": "civil-site-9", "company": "BuildCo", "type": "Stipend", "stipend": "5000", "fee": 0},
                    ],
                    "meta": {"pagination": {"has_more": False}},
                }
            else:
                resp.json.return_value = {
                    "data": [
                        {"id": 3, "title": "ML Intern", "slug": "ml-intern-3", "company": "FreeMLCo", "type": "Free", "fee": 0},
                        {"id": 4, "title": "Paid Bootcamp", "slug": "paid-boot-4", "company": "FeeCo", "type": "Free", "fee": 4999},
                    ],
                    "meta": {"pagination": {"has_more": False}},
                }
            return resp

        fake_session.get.side_effect = fake_get

        with self.app.app_context(), patch("portal.vtu_client.time.sleep"):
            conn = get_db()
            res = run_user_apply_job(conn, 1, trigger_type="manual", api_session=fake_session)
            self.assertEqual(res["applied"], 2)
            rows = conn.execute("SELECT company, status, recruiter_message, notes FROM applications WHERE user_id=1").fetchall()
            statuses = {r["company"]: r["status"] for r in rows}
            self.assertEqual(statuses["OpenTech"], "Ready to Apply")
            self.assertEqual(statuses["FreeMLCo"], "Ready to Apply")
            self.assertNotIn("BuildCo", statuses)
            self.assertNotIn("FeeCo", statuses)
            for r in rows:
                self.assertIn("https://vtu.internyet.in/internships/", r["notes"])
                self.assertTrue(r["recruiter_message"])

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

    def test_extension_queue_api_token_and_isolation(self):
        # Owner registers & gets Ready to Apply row + API token
        self._register("owner_q", "ownerq@vtu.ac.in", "owner123", "Owner Q", "CSE")
        self.client.get("/settings")
        with self.app.app_context():
            conn = get_db()
            owner_tok = conn.execute("SELECT api_token FROM users WHERE id=1").fetchone()["api_token"]
            self.assertTrue(len(owner_tok) >= 20)
            app_id = conn.execute(
                """INSERT INTO applications
                   (user_id, internship_key, category, status, source, title, company,
                    internship_type, stipend, recruiter_message, notes)
                   VALUES (1,'acme::ai','DISCOVERED','Ready to Apply','Live','AI Intern','Acme','Stipend','8000','Hello Acme','https://vtu.internyet.in/internships/ai-1')"""
            ).lastrowid
            conn.commit()

        # Friend registers -> unpaid token blocked (402), no token blocked (401)
        self.client.post("/logout")
        self._register("friend_q", "friendq@vtu.ac.in", "friend123", "Friend Q", "CSE")
        self.client.get("/settings")
        with self.app.app_context():
            friend_tok = get_db().execute("SELECT api_token FROM users WHERE id=2").fetchone()["api_token"]

        self.client.post("/logout")
        self.assertEqual(self.client.get("/api/me/queue").status_code, 401)
        self.assertEqual(
            self.client.get("/api/me/queue", headers={"Authorization": f"Bearer {friend_tok}"}).status_code,
            402,
        )

        # Owner token fetches queue and marks item Applied
        q_res = self.client.get("/api/me/queue", headers={"Authorization": f"Bearer {owner_tok}"})
        self.assertEqual(q_res.status_code, 200)
        payload = q_res.get_json()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["queue"][0]["message"], "Hello Acme")

        # Unpaid friend is blocked (402); even after paying, cannot mark owner's item (404)
        bad_unpaid = self.client.post(
            f"/api/me/queue/{app_id}/mark",
            headers={"Authorization": f"Bearer {friend_tok}"},
            json={"status": "Applied"},
        )
        self.assertEqual(bad_unpaid.status_code, 402)
        with self.app.app_context():
            get_db().execute("UPDATE users SET is_paid=1 WHERE id=2")
            get_db().commit()
        bad_mark = self.client.post(
            f"/api/me/queue/{app_id}/mark",
            headers={"Authorization": f"Bearer {friend_tok}"},
            json={"status": "Applied"},
        )
        self.assertEqual(bad_mark.status_code, 404)

        # Owner marks Applied cleanly
        ok_mark = self.client.post(
            f"/api/me/queue/{app_id}/mark",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"status": "Applied"},
        )
        self.assertEqual(ok_mark.status_code, 200)
        self.assertEqual(
            self.client.get("/api/me/queue", headers={"Authorization": f"Bearer {owner_tok}"}).get_json()["count"],
            0,
        )

    def test_account_uid_tamper_protection_and_extension_sync(self):
        # Owner registers & gets unique VTU-XXXXXXXX account_uid
        self._register("owner_t", "ownert@vtu.ac.in", "owner123", "Owner T", "CSE")
        with self.app.app_context():
            owner_row = get_db().execute("SELECT id, account_uid, api_token FROM users WHERE id=1").fetchone()
            owner_uid = owner_row["account_uid"]
            owner_tok = owner_row["api_token"]
            self.assertTrue(owner_uid.startswith("VTU-") and len(owner_uid) == 12)

        # Owner locks vtu_email
        self.client.post("/settings", data={"full_name": "Owner T", "departments": ["CSE"], "types": ["Free"], "vtu_email": "student1@vtu.ac.in"})

        # Setup page and extension zip download work for paid/owner
        setup_res = self.client.get("/setup")
        self.assertEqual(setup_res.status_code, 200)
        self.assertIn(owner_uid.encode("utf-8"), setup_res.data)
        zip_res = self.client.get("/extension/download")
        self.assertEqual(zip_res.status_code, 200)
        self.assertEqual(zip_res.mimetype, "application/zip")

        # Tampered X-Account-ID header is rejected with HTTP 403
        tampered = self.client.get(
            "/api/me/queue",
            headers={"Authorization": f"Bearer {owner_tok}", "X-Account-ID": "VTU-TAMPERED"},
        )
        self.assertEqual(tampered.status_code, 403)

        # Mismatched or missing X-VTU-Email is rejected with 403 once vtu_email is locked
        wrong_vtu = self.client.post(
            "/api/me/sync-applied",
            headers={"Authorization": f"Bearer {owner_tok}", "X-Account-ID": owner_uid, "X-VTU-Email": "other.friend@vtu.ac.in"},
            json={"applications": [{"title": "Python Intern", "company": "TestCorp", "status": "Applied"}]},
        )
        self.assertEqual(wrong_vtu.status_code, 403)
        missing_vtu = self.client.post(
            "/api/me/sync-applied",
            headers={"Authorization": f"Bearer {owner_tok}", "X-Account-ID": owner_uid},
            json={"applications": [{"title": "Python Intern", "company": "TestCorp", "status": "Applied"}]},
        )
        self.assertEqual(missing_vtu.status_code, 403)

        # Matching X-Account-ID + X-VTU-Email succeeds and sync-applied stores rows
        ok_sync = self.client.post(
            "/api/me/sync-applied",
            headers={"Authorization": f"Bearer {owner_tok}", "X-Account-ID": owner_uid, "X-VTU-Email": "student1@vtu.ac.in"},
            json={"applications": [
                {"title": "Python Intern", "company": "TestCorp", "status": "Applied", "internship_type": "Free", "applied_date": "2026-12-26"}
            ]},
        )
        self.assertEqual(ok_sync.status_code, 200)
        self.assertEqual(ok_sync.get_json()["synced"], 1)
        apps_res = self.client.get("/api/me/applications").get_json()
        self.assertEqual(apps_res["account_uid"], owner_uid)
        self.assertTrue(any(a["company"] == "TestCorp" for a in apps_res["applications"]))

        # Second account cannot bind the same locked vtu_email or access /setup unpaid
        self.client.post("/logout")
        self._register("friend_t", "friendt@vtu.ac.in", "friend123", "Friend T", "CSE")
        self.assertEqual(self.client.get("/setup").status_code, 302)
        self.assertEqual(self.client.get("/extension/download").status_code, 402)
        dup_res = self.client.post(
            "/settings",
            data={"full_name": "Friend T", "departments": ["CSE"], "types": ["Free"], "vtu_email": "student1@vtu.ac.in"},
            follow_redirects=True,
        )
        self.assertIn(b"already linked to another account", dup_res.data)

    def test_catalog_skips_scrutiny_disabled_and_expired(self):
        self._register("owner_f", "ownerf@vtu.ac.in", "owner123", "Owner F", "CSE")

        class _FakeCatalogResp:
            status_code = 200
            def json(self):
                return {
                    "data": [
                        {"id": 1, "title": "AI Intern", "company": {"name": "ScrutinyCo", "is_under_scrutiny": True, "is_application_enabled": True}, "type": "Free", "deadline": "2099-12-31"},
                        {"id": 2, "title": "Python Intern", "company": {"name": "ClosedCo", "is_under_scrutiny": False, "is_application_enabled": False}, "type": "Free", "deadline": "2099-12-31"},
                        {"id": 3, "title": "Backend Intern", "company": {"name": "ExpiredCo", "is_under_scrutiny": False, "is_application_enabled": True}, "type": "Free", "deadline": "2020-01-01"},
                        {"id": 4, "title": "Software Intern", "company": {"name": "OpenCo", "is_under_scrutiny": False, "is_application_enabled": True}, "type": "Free", "deadline": "2099-12-31", "slug": "open-1"},
                    ],
                    "meta": {"pagination": {"has_more": False}},
                }

        class _FakeSess:
            headers = {}
            def get(self, *_a, **_k):
                return _FakeCatalogResp()

        with self.app.app_context():
            res = run_user_apply_job(get_db(), 1, api_session=_FakeSess())
            self.assertTrue(res["ok"])
            self.assertEqual(res["applied"], 1)
            rows = get_db().execute("SELECT company FROM applications WHERE user_id=1").fetchall()
            self.assertEqual([r["company"] for r in rows], ["OpenCo"])

    def test_post_payment_portal_and_paid_only_admin_chat(self):
        # Owner registers first
        self._register("owner_c", "ownerc@vtu.ac.in", "owner123", "Owner C", "CSE")
        self.client.post("/logout")

        # Friend registers unpaid -> Chat hidden on dashboard, /chat & /api/chat/messages gated
        self._register("friend_c", "friendc@vtu.ac.in", "friend123", "Friend C", "CSE")
        dash_unpaid = self.client.get("/dashboard")
        self.assertNotIn(b"Chat with Admin", dash_unpaid.data)
        self.assertEqual(self.client.get("/chat").status_code, 302)
        self.assertEqual(self.client.get("/api/chat/messages").status_code, 402)
        self.assertEqual(self.client.get("/admin/chats").status_code, 403)
        pay_ok_unpaid = self.client.get("/payment-success")
        self.assertEqual(pay_ok_unpaid.status_code, 200)
        self.assertIn(b"Confirm Payment ID", pay_ok_unpaid.data)

        # Owner approves friend -> /payment-success unlocks, Chat with Admin appears & works
        self.client.post("/logout")
        self.client.post("/login", data={"identifier": "owner_c", "password": "owner123"})
        self.client.post("/owner/approve/2")
        self.client.post("/logout")

        self.client.post("/login", data={"identifier": "friend_c", "password": "friend123"})
        pay_ok_paid = self.client.get("/payment-success")
        self.assertIn(b"Lifetime Access Unlocked", pay_ok_paid.data)
        self.assertIn(b"Chat with Admin", pay_ok_paid.data)
        dash_paid = self.client.get("/dashboard")
        self.assertIn(b"Chat with Admin", dash_paid.data)
        self.client.post("/chat", data={"body": "Hi Admin, please help with my CSE apply!"})

        # Owner sees unread count on dashboard + /admin/chats and replies
        self.client.post("/logout")
        self.client.post("/login", data={"identifier": "owner_c", "password": "owner123"})
        owner_dash = self.client.get("/dashboard")
        self.assertIn(b"Admin Chats (1)", owner_dash.data)
        admin_inbox = self.client.get("/admin/chats")
        self.assertIn(b"friend_c", admin_inbox.data)
        self.client.post("/admin/chat/2", data={"body": "Got it! Checking your CSE setup now."})

        # Friend receives Admin reply on /chat without exposing owner name
        self.client.post("/logout")
        self.client.post("/login", data={"identifier": "friend_c", "password": "friend123"})
        chat_page = self.client.get("/chat")
        self.assertIn(b"Got it! Checking your CSE setup now.", chat_page.data)
        self.assertNotIn(b"Owner C", chat_page.data)


if __name__ == "__main__":
    unittest.main()
