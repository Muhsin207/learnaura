"""End-to-end tests using Flask's test client and a fake WhatsApp provider.

Run:  python -m unittest discover -s tests -v
"""
import os
import re
import tempfile
import unittest
from datetime import datetime, time
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from unittest.mock import patch

from app import create_app
from app.attendance import service
from app.db import get_db
from app.notifications.service import MAX_ATTEMPTS, dispatch_pending
from app.notifications.whatsapp import Outgoing, SendResult, WhatsAppCloudProvider, build_provider
from app.security import hash_password, safe_next_url
from app.utils import local_today, normalize_phone, utcnow


class FakeProvider:
    """Records every message; can be told to fail."""
    name = "fake"

    def __init__(self):
        self.sent, self.fail = [], False

    def send(self, message: Outgoing) -> SendResult:
        if self.fail:
            return SendResult(ok=False, error="simulated outage")
        self.sent.append(message)
        return SendResult(ok=True, message_id=f"fake-{len(self.sent)}")


class BaseCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.app = create_app({"TESTING": True, "DATABASE": self.db_path,
                               "WHATSAPP_PROVIDER": "console"})
        self.provider = FakeProvider()
        self.app.extensions["whatsapp_provider"] = self.provider
        self.client = self.app.test_client()
        with self.app.app_context():
            db = get_db()
            for username, role in (("admin", "admin"), ("teacher", "teacher")):
                db.execute("INSERT INTO users (username, full_name, password_hash, role, created_at) "
                           "VALUES (?, ?, ?, ?, ?)",
                           (username, username.title(), hash_password("password123"), role, utcnow()))
            db.execute("INSERT INTO classes (name) VALUES ('10-A')")
            for roll, name, phone in (("1", "Asha", "+919000000001"), ("2", "Ben", "+919000000002"),
                                      ("3", "Chitra", "+919000000003")):
                db.execute("INSERT INTO students (class_id, roll_no, name, guardian_name, "
                           "guardian_phone, created_at) VALUES (1, ?, ?, ?, ?, ?)",
                           (roll, name, f"Parent of {name}", phone, utcnow()))
            db.commit()

    def tearDown(self):
        os.remove(self.db_path)

    # -- helpers --
    def token(self, client=None):
        client = client or self.client
        with client.session_transaction() as sess:
            if "_csrf" not in sess:
                sess["_csrf"] = "test-token"
            return sess["_csrf"]

    def post(self, url, data=None, client=None, **kw):
        client = client or self.client
        payload = dict(data or {})
        payload["csrf_token"] = self.token(client)
        if url == "/login":
            html = client.get(url).get_data(as_text=True)
            challenge = re.search(r'name="captcha_token" value="([^"]+)"', html)
            question = re.search(r"Security check: (\d+) - (\d+) =", html)
            payload.update({
                "captcha_token": challenge.group(1),
                "captcha_answer": str(int(question.group(1)) - int(question.group(2))),
            })
        return client.post(url, data=payload, **kw)

    def login(self, username="admin", client=None):
        return self.post("/login", {"username": username, "password": "password123"}, client=client)

    def today(self):
        """School-local date, exactly as the app computes it."""
        return local_today(self.app.config["TIMEZONE"]).isoformat()

    def new_session(self, title=""):
        self.login()
        self.post("/attendance/new", {"class_id": "1", "session_date": self.today(), "title": title})
        with self.app.app_context():
            return get_db().execute("SELECT MAX(id) FROM attendance_sessions").fetchone()[0]


class UtilsTests(unittest.TestCase):
    def test_normalize_phone(self):
        cases = {
            "9876543210": "+919876543210",
            "09876543210": "+919876543210",
            "98765 43210": "+919876543210",
            "919876543210": "+919876543210",
            "+91 98765-43210": "+919876543210",
            "0091 9876543210": "+919876543210",
            "+14155552671": "+14155552671",
        }
        for raw, expected in cases.items():
            self.assertEqual(normalize_phone(raw, "91"), expected, raw)
        for bad in ("", None, "abc", "123", "+0123456789", "98765x43210"):
            self.assertIsNone(normalize_phone(bad, "91"), bad)

    def test_safe_next_url(self):
        self.assertEqual(safe_next_url("/attendance/"), "/attendance/")
        for bad in ("//evil.com", "http://evil.com", "https://evil.com/x", "evil.com", "/\\evil.com", ""):
            self.assertIsNone(safe_next_url(bad), bad)


class AuthTests(BaseCase):
    def test_login_required(self):
        response = self.client.get("/attendance/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_login_success_and_failure(self):
        bad = self.post("/login", {"username": "admin", "password": "wrong"})
        self.assertEqual(bad.status_code, 200)
        self.assertIn(b"Invalid username or password", bad.data)
        self.assertIn(b'<dialog class="flash error"', bad.data)
        self.assertIn(b'<button type="submit">Dismiss</button>', bad.data)
        self.assertEqual(self.login().status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_open_redirect_blocked(self):
        response = self.post("/login", {"username": "admin", "password": "password123",
                                        "next": "https://evil.com"})
        self.assertEqual(response.headers["Location"], "/")

    def test_csrf_enforced(self):
        self.login()
        self.assertEqual(self.client.post("/attendance/new", data={"class_id": "1"}).status_code, 400)

    def test_logout_requires_post_and_clears_session(self):
        self.login()
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.post("/logout")
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_deactivated_user_loses_access_immediately(self):
        self.login("teacher")
        with self.app.app_context():
            get_db().execute("UPDATE users SET is_active = 0 WHERE username = 'teacher'")
            get_db().commit()
        self.assertEqual(self.client.get("/attendance/").status_code, 302)


class PermissionTests(BaseCase):
    def test_teacher_cannot_use_admin_modules(self):
        self.login("teacher")
        self.assertEqual(self.client.get("/users/").status_code, 403)
        self.assertEqual(self.client.get("/students/classes").status_code, 403)
        self.assertEqual(self.client.get("/students/import").status_code, 403)
        self.assertEqual(self.client.get("/notifications/").status_code, 403)

    def test_teacher_can_add_student_without_student_management_access(self):
        self.login("teacher")
        page = self.client.get("/students/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Add student", page.data)
        self.assertNotIn(b"Import CSV", page.data)
        self.assertEqual(self.client.get("/students/new").status_code, 200)
        response = self.post("/students/new", {
            "class_id": "1", "roll_no": "T4", "name": "Teacher-added student",
            "guardian_name": "Parent", "guardian_phone": "9876543210",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/students/1/edit").status_code, 403)
        self.assertEqual(self.client.get("/students/classes").status_code, 403)
        self.assertEqual(self.client.get("/students/import").status_code, 403)
        self.assertEqual(self.post("/students/1/toggle").status_code, 403)
        with self.app.app_context():
            student = get_db().execute(
                "SELECT class_id, guardian_phone FROM students WHERE roll_no = 'T4'"
            ).fetchone()
        self.assertEqual((student["class_id"], student["guardian_phone"]), (1, "+919876543210"))

    def test_teacher_can_finalize_todays_scheduled_attendance_and_notify(self):
        with self.app.app_context():
            teacher_id = get_db().execute(
                "SELECT id FROM users WHERE username = 'teacher'"
            ).fetchone()[0]
            get_db().execute(
                """INSERT INTO class_timetable
                   (class_id, teacher_id, weekday, start_time, end_time, subject, created_at)
                   VALUES (1, ?, ?, '09:00', '10:00', 'Math', ?)""",
                (teacher_id, local_today(self.app.config["TIMEZONE"]).weekday(), utcnow()),
            )
            get_db().commit()
        session_id = self.new_session()
        teacher = self.app.test_client()
        self.login("teacher", client=teacher)
        scheduled_now = datetime.combine(
            local_today(self.app.config["TIMEZONE"]), time(9, 30),
            ZoneInfo(self.app.config["TIMEZONE"]),
        )
        with patch("app.attendance.routes.local_now", return_value=scheduled_now):
            page = teacher.get(f"/attendance/{session_id}")
            self.assertIn(b"Save marks &amp; send WhatsApp alerts", page.data)
            self.assertNotIn(b">Save marks</button>", page.data)
            self.assertEqual(self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"},
                                       client=teacher).status_code, 302)
            page = teacher.get(f"/attendance/{session_id}")
        self.assertIn(b"finalized", page.data)

        with self.app.app_context():
            session = get_db().execute(
                "SELECT status, finalized_by FROM attendance_sessions WHERE id = ?",
                (session_id,)).fetchone()
            saved_status = get_db().execute(
                "SELECT status FROM attendance_records WHERE session_id = ? AND student_id = 1",
                (session_id,)).fetchone()[0]
            teacher_id = get_db().execute(
                "SELECT id FROM users WHERE username = 'teacher'").fetchone()[0]
        self.assertEqual((session["status"], session["finalized_by"]),
                         ("finalized", teacher_id))
        self.assertEqual(saved_status, "present")
        self.assertEqual(len(self.provider.sent), 2)


class StudentTests(BaseCase):
    def test_invalid_phone_rejected(self):
        self.login()
        self.post("/students/new", {"class_id": "1", "roll_no": "9", "name": "Dev",
                                    "guardian_phone": "12345"})
        with self.app.app_context():
            self.assertIsNone(get_db().execute("SELECT 1 FROM students WHERE roll_no = '9'").fetchone())

    def test_phone_is_normalised_on_save_and_duplicate_roll_rejected(self):
        self.login()
        data = {"class_id": "1", "roll_no": "9", "name": "Dev", "guardian_phone": "98765 43210"}
        self.post("/students/new", data)
        self.post("/students/new", data)
        with self.app.app_context():
            rows = get_db().execute("SELECT guardian_phone FROM students WHERE roll_no = '9'").fetchall()
        self.assertEqual([r[0] for r in rows], ["+919876543210"])


class BroadcastTests(BaseCase):
    def test_click_to_chat_disables_automatic_broadcasts_and_retries(self):
        self.app.config["WHATSAPP_PROVIDER"] = "click_to_chat"
        self.app.extensions["whatsapp_provider"] = None
        self.login()

        self.assertEqual(self.client.get("/notifications/").status_code, 200)
        self.assertEqual(self.client.get("/notifications/broadcasts").status_code, 200)
        response = self.post(
            "/notifications/broadcasts",
            {"class_id": "1", "message": "Class test tomorrow"},
            follow_redirects=True,
        )
        self.assertIn(b"Class-wide messages require automatic WhatsApp delivery", response.data)
        retry_response = self.post("/notifications/retry", follow_redirects=True)
        self.assertIn(b"Automatic retries are unavailable in click-to-chat mode", retry_response.data)
        with self.app.app_context():
            count = get_db().execute("SELECT COUNT(*) FROM whatsapp_broadcasts").fetchone()[0]
        self.assertEqual(count, 0)

    def test_class_message_reaches_active_guardians_and_is_logged(self):
        self.login()
        self.app.config["WHATSAPP_BROADCAST_TEMPLATE_NAME"] = "class_notice"
        message = "Dear students, we have a class test tomorrow."
        response = self.post("/notifications/broadcasts", {
            "class_id": "1", "message": message,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/notifications/broadcasts/1")
        self.assertEqual(len(self.provider.sent), 3)
        self.assertTrue(all(item.text == message for item in self.provider.sent))
        self.assertTrue(all(item.template_name == "class_notice" for item in self.provider.sent))
        self.assertTrue(all(item.template_params == (message,) for item in self.provider.sent))
        with self.app.app_context():
            rows = get_db().execute(
                """SELECT r.status, r.phone, b.message
                   FROM whatsapp_broadcast_recipients r
                   JOIN whatsapp_broadcasts b ON b.id = r.broadcast_id
                   ORDER BY r.phone""").fetchall()
        self.assertEqual([(r["status"], r["phone"], r["message"]) for r in rows],
                         [("sent", f"+91900000000{i}", message) for i in (1, 2, 3)])

    def test_failed_class_messages_can_be_retried(self):
        self.login()
        self.provider.fail = True
        self.post("/notifications/broadcasts", {
            "class_id": "1", "message": "Class test tomorrow",
        })
        with self.app.app_context():
            rows = get_db().execute(
                "SELECT status, attempts FROM whatsapp_broadcast_recipients ORDER BY id"
            ).fetchall()
        self.assertEqual([(r["status"], r["attempts"]) for r in rows], [("failed", 1)] * 3)

        self.provider.fail = False
        self.post("/notifications/broadcasts/1/retry")
        with self.app.app_context():
            rows = get_db().execute(
                "SELECT status, attempts FROM whatsapp_broadcast_recipients ORDER BY id"
            ).fetchall()
        self.assertEqual([(r["status"], r["attempts"]) for r in rows], [("sent", 2)] * 3)
        self.assertEqual(len(self.provider.sent), 3)

    def test_only_admin_can_send_class_messages(self):
        self.login("teacher")
        self.assertEqual(self.client.get("/notifications/broadcasts").status_code, 403)
        self.assertEqual(self.post("/notifications/broadcasts", {
            "class_id": "1", "message": "Class test tomorrow",
        }).status_code, 403)


class DailyTeacherReportTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.app.config.update({
            "WHATSAPP_PROVIDER": "cloud_api",
            "WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME": "teacher_daily_summary",
            "WHATSAPP_TEACHER_DAILY_TEMPLATE_LANG": "en",
        })
        self.app.extensions["whatsapp_provider"] = self.provider
        self.school_day = local_today(self.app.config["TIMEZONE"])
        with self.app.app_context():
            db = get_db()
            teacher_id = db.execute(
                "SELECT id FROM users WHERE username = 'teacher'"
            ).fetchone()[0]
            db.execute(
                "UPDATE users SET phone = '+919000000099' WHERE id = ?", (teacher_id,)
            )
            db.execute(
                """INSERT INTO class_timetable
                   (class_id, teacher_id, weekday, start_time, end_time, subject, created_at)
                   VALUES (1, ?, ?, '08:00', '09:00', 'Math', ?)""",
                (teacher_id, self.school_day.weekday(), utcnow()),
            )
            db.commit()

    def _after_school(self):
        return datetime.combine(
            self.school_day, time(18, 0), ZoneInfo(self.app.config["TIMEZONE"])
        )

    def test_admin_finalizes_day_and_sends_one_teacher_summary(self):
        session_id = self.new_session()
        with patch("app.attendance.routes.local_now", return_value=self._after_school()):
            response = self.post("/attendance/day/finalize")
            self.assertEqual(response.status_code, 302)

            with self.app.app_context():
                session = get_db().execute(
                    "SELECT status FROM attendance_sessions WHERE id = ?", (session_id,)
                ).fetchone()
                recipient = get_db().execute(
                    """SELECT phone, message, status FROM teacher_daily_report_recipients"""
                ).fetchone()
            self.assertEqual(session["status"], "finalized")
            self.assertEqual(recipient["phone"], "+919000000099")
            self.assertEqual(recipient["status"], "sent")
            self.assertIn("absent 3", recipient["message"])
            self.assertEqual(len(self.provider.sent), 4)
            teacher_message = next(
                message for message in self.provider.sent
                if message.phone == "+919000000099"
            )
            self.assertEqual(teacher_message.template_name, "teacher_daily_summary")
            self.assertEqual(teacher_message.template_params, (recipient["message"],))

            self.post("/attendance/day/finalize")
            self.assertEqual(len(self.provider.sent), 4)

    def test_day_finalize_is_admin_only(self):
        teacher = self.app.test_client()
        self.login("teacher", client=teacher)
        self.assertEqual(
            self.post("/attendance/day/finalize", client=teacher).status_code, 403
        )

    def test_missing_cloud_api_does_not_finalize_sessions(self):
        session_id = self.new_session()
        self.app.config["WHATSAPP_PROVIDER"] = "click_to_chat"
        with patch("app.attendance.routes.local_now", return_value=self._after_school()):
            response = self.post("/attendance/day/finalize", follow_redirects=True)
        self.assertIn(b"require WhatsApp Cloud API", response.data)
        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM attendance_sessions WHERE id = ?", (session_id,)
            ).fetchone()[0]
        self.assertEqual(status, "open")

    def test_day_finalize_waits_until_last_timetable_period_ends(self):
        session_id = self.new_session()
        before_school_ends = datetime.combine(
            self.school_day, time(8, 30), ZoneInfo(self.app.config["TIMEZONE"]))
        with patch("app.attendance.routes.local_now", return_value=before_school_ends):
            response = self.post("/attendance/day/finalize", follow_redirects=True)
        self.assertIn(b"after the last scheduled class ends at 09:00", response.data)
        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM attendance_sessions WHERE id = ?", (session_id,)
            ).fetchone()[0]
        self.assertEqual(status, "open")


class AttendanceFlowTests(BaseCase):
    def test_click_to_chat_prepares_guardian_links_without_sending(self):
        self.app.config["WHATSAPP_PROVIDER"] = "click_to_chat"
        self.app.extensions["whatsapp_provider"] = None
        session_id = self.new_session()

        response = self.post(
            f"/attendance/{session_id}/finalize",
            {"status_1": "present"},
            follow_redirects=True,
        )

        self.assertIn(b"messages have not been sent yet", response.data)
        self.assertIn(b"tap <strong>Send</strong>", response.data)
        links = re.findall(r'href="(https://wa\.me/[^"]+)"', response.get_data(as_text=True))
        self.assertEqual(len(links), 2)
        self.assertEqual(
            {urlsplit(link).netloc + urlsplit(link).path for link in links},
            {"wa.me/919000000002", "wa.me/919000000003"},
        )
        messages = [parse_qs(urlsplit(link).query)["text"][0] for link in links]
        self.assertTrue(any("Ben of 10-A was marked absent" in text for text in messages))
        self.assertEqual(self.provider.sent, [])
        with self.app.app_context():
            count = get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_finalize_marks_unmarked_absent_and_messages_only_absentees(self):
        session_id = self.new_session()
        # Asha present, Ben explicitly absent, Chitra left unmarked.
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present", "status_2": "absent"})

        with self.app.app_context():
            records = {r["student_id"]: (r["status"], r["auto_marked"]) for r in get_db().execute(
                "SELECT * FROM attendance_records WHERE session_id = ?", (session_id,))}
        self.assertEqual(records, {1: ("present", 0), 2: ("absent", 0), 3: ("absent", 1)})
        self.assertEqual(sorted(m.phone for m in self.provider.sent),
                         ["+919000000002", "+919000000003"])
        self.assertIn("Ben", self.provider.sent[0].text)

    def test_finalize_twice_sends_nothing_new(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        count = len(self.provider.sent)
        response = self.post(f"/attendance/{session_id}/finalize", follow_redirects=True)
        self.assertIn(b"finalized", response.data)
        self.assertEqual(len(self.provider.sent), count)

    def test_marks_locked_after_finalize(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        self.post(f"/attendance/{session_id}/save", {"status_3": "present"})
        with self.app.app_context():
            status = get_db().execute("SELECT status FROM attendance_records WHERE session_id = ? "
                                      "AND student_id = 3", (session_id,)).fetchone()[0]
        self.assertEqual(status, "absent")

    def test_all_present_sends_no_messages(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize",
                  {"status_1": "present", "status_2": "late", "status_3": "present"})
        self.assertEqual(self.provider.sent, [])

    def test_failed_send_keeps_attendance_and_can_be_retried(self):
        session_id = self.new_session()
        self.provider.fail = True
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        with self.app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT status FROM attendance_sessions WHERE id = ?",
                                        (session_id,)).fetchone()[0], "finalized")
            rows = db.execute("SELECT status, attempts, error FROM notifications").fetchall()
        self.assertEqual([(r[0], r[1], r[2]) for r in rows], [("failed", 1, "simulated outage")] * 2)

        self.provider.fail = False
        self.post("/notifications/retry")
        with self.app.app_context():
            rows = get_db().execute("SELECT status, attempts FROM notifications").fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [("sent", 2)] * 2)
        self.assertEqual(len(self.provider.sent), 2)

    def test_retry_stops_after_max_attempts(self):
        session_id = self.new_session()
        self.provider.fail = True
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        for _ in range(MAX_ATTEMPTS + 2):
            self.post("/notifications/retry")
        with self.app.app_context():
            attempts = {r[0] for r in get_db().execute("SELECT attempts FROM notifications")}
        self.assertEqual(attempts, {MAX_ATTEMPTS})

    def test_provider_exception_is_contained(self):
        session_id = self.new_session()

        class Exploding:
            def send(self, _m):
                raise RuntimeError("boom")

        self.app.extensions["whatsapp_provider"] = Exploding()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        with self.app.app_context():
            errors = [r[0] for r in get_db().execute("SELECT error FROM notifications")]
        self.assertTrue(all("boom" in e for e in errors) and len(errors) == 2)

    def test_stale_sending_row_is_picked_up_again(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present", "status_2": "present"})
        with self.app.app_context():
            db = get_db()
            db.execute("UPDATE notifications SET status = 'sending', attempts = 1, "
                       "updated_at = '2000-01-01T00:00:00+00:00', provider_message_id = NULL, "
                       "sent_at = NULL")
            db.commit()
            outcome = dispatch_pending(db, self.provider)
        self.assertEqual(outcome["sent"], 1)

    def test_rejects_student_from_other_class_and_bad_status(self):
        session_id = self.new_session()
        with self.app.app_context():
            db = get_db()
            with self.assertRaises(service.AttendanceError):
                service.save_marks(db, session_id, {999: "present"}, 1)
            with self.assertRaises(service.AttendanceError):
                service.parse_marks({"status_1": "excused"})

    def test_future_and_duplicate_sessions_rejected(self):
        self.login()
        self.post("/attendance/new", {"class_id": "1", "session_date": "2999-01-01"})
        self.post("/attendance/new", {"class_id": "1", "session_date": self.today()})
        self.post("/attendance/new", {"class_id": "1", "session_date": self.today()})
        with self.app.app_context():
            count = get_db().execute("SELECT COUNT(*) FROM attendance_sessions").fetchone()[0]
        self.assertEqual(count, 1)

    def test_pages_render(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        for url in ("/", "/attendance/", f"/attendance/{session_id}", "/students/",
                    "/students/classes", "/students/new", "/students/1/edit", "/notifications/",
                    "/notifications/?status=sent", "/users/", "/users/new", "/attendance/new"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertEqual(self.client.get("/attendance/9999").status_code, 404)


class RegressionTests(BaseCase):
    """One test per bug found during code review."""

    def test_real_csrf_flow_through_rendered_page(self):
        # No manual token injection: read the token from the real login page like a browser.
        html = self.client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        captcha_token = re.search(r'name="captcha_token" value="([^"]+)"', html).group(1)
        question = re.search(r"Security check: (\d+) - (\d+) =", html)
        captcha_answer = str(int(question.group(1)) - int(question.group(2)))
        response = self.client.post("/login", data={"username": "admin", "password": "password123",
                                                    "csrf_token": token, "captcha_token": captcha_token,
                                                    "captcha_answer": captcha_answer})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post("/login", data={"username": "admin",
                                                          "password": "password123"}).status_code, 400)

    def test_account_locks_after_repeated_failures(self):
        for _ in range(5):   # documented policy: locked after 5 consecutive failures
            self.post("/login", {"username": "admin", "password": "wrong"})
        # Correct password is now refused too, until the lock expires.
        self.post("/login", {"username": "admin", "password": "password123"})
        self.assertEqual(self.client.get("/").status_code, 302)
        with self.app.app_context():   # simulate lock expiry
            get_db().execute("UPDATE users SET locked_until = '2000-01-01T00:00:00+00:00'")
            get_db().commit()
        self.assertEqual(self.login().status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)
        with self.app.app_context():
            row = get_db().execute("SELECT failed_attempts, locked_until FROM users "
                                   "WHERE username = 'admin'").fetchone()
        self.assertEqual((row[0], row[1]), (0, None))

    def test_unauthenticated_post_redirect_has_no_next(self):
        response = self.client.post("/attendance/1/finalize", data={"csrf_token": self.token()})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("next=", response.headers["Location"])
        get_response = self.client.get("/attendance/")
        self.assertIn("next=", get_response.headers["Location"])

    def test_time_budget_defers_sending_then_retry_delivers(self):
        self.app.config["DISPATCH_TIME_BUDGET_SECONDS"] = 0
        session_id = self.new_session()
        response = self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"},
                             follow_redirects=True)
        self.assertIn(b"still queued", response.data)
        self.assertEqual(self.provider.sent, [])
        with self.app.app_context():
            statuses = {r[0] for r in get_db().execute("SELECT status FROM notifications")}
        self.assertEqual(statuses, {"pending"})

        self.app.config["DISPATCH_TIME_BUDGET_SECONDS"] = 15
        self.post("/notifications/retry")
        self.assertEqual(len(self.provider.sent), 2)

    def test_finalize_cannot_be_used_to_edit_a_locked_session(self):
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        before = len(self.provider.sent)
        # Second finalize carrying new marks must be rejected without touching anything.
        self.post(f"/attendance/{session_id}/finalize", {"status_2": "present", "status_3": "present"})
        with self.app.app_context():
            statuses = {r[0]: r[1] for r in get_db().execute(
                "SELECT student_id, status FROM attendance_records WHERE session_id = ?", (session_id,))}
        self.assertEqual(statuses, {1: "present", 2: "absent", 3: "absent"})
        self.assertEqual(len(self.provider.sent), before)

    def test_queueing_twice_never_duplicates_notifications(self):
        from app.notifications.service import queue_absence_notifications
        session_id = self.new_session()
        self.post(f"/attendance/{session_id}/finalize", {"status_1": "present"})
        with self.app.app_context():
            db = get_db()
            self.assertEqual(queue_absence_notifications(db, session_id), 0)   # already queued
            db.commit()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 2)

    def test_local_today_respects_timezone(self):
        try:
            far_east, far_west = ZoneInfo("Pacific/Kiritimati"), ZoneInfo("Etc/GMT+12")
        except ZoneInfoNotFoundError:
            self.skipTest("tz database not installed")
        # 26 hours apart, so the calendar dates always differ.
        self.assertNotEqual(local_today("Pacific/Kiritimati"), local_today("Etc/GMT+12"))
        self.assertEqual(local_today("Not/AZone"), local_today("UTC"))   # safe fallback


class CloudProviderTests(unittest.TestCase):
    def test_click_to_chat_mode_has_no_automatic_provider(self):
        self.assertIsNone(build_provider({"WHATSAPP_PROVIDER": "click_to_chat"}))

    def test_template_payload(self):
        provider = WhatsAppCloudProvider("tok", "123", template_name="absence_alert")
        payload = provider.build_payload(Outgoing("+919876543210", "text", ("Asha", "10-A", "2026-11-16")))
        self.assertEqual(payload["to"], "919876543210")
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["template"]["name"], "absence_alert")
        self.assertEqual([p["text"] for p in payload["template"]["components"][0]["parameters"]],
                         ["Asha", "10-A", "2026-11-16"])

    def test_text_payload_when_no_template(self):
        payload = WhatsAppCloudProvider("tok", "123").build_payload(Outgoing("+919876543210", "hello"))
        self.assertEqual(payload["type"], "text")
        self.assertEqual(payload["text"]["body"], "hello")

    def test_message_can_override_the_default_template(self):
        provider = WhatsAppCloudProvider("tok", "123", template_name="absence_alert")
        payload = provider.build_payload(Outgoing(
            "+919876543210", "invite", ("https://school.example/setup/abc",),
            template_name="portal_invite",
        ))
        self.assertEqual(payload["template"]["name"], "portal_invite")
        self.assertEqual(payload["template"]["components"][0]["parameters"][0]["text"],
                         "https://school.example/setup/abc")

    def test_message_can_explicitly_disable_the_default_template(self):
        provider = WhatsAppCloudProvider("tok", "123", template_name="absence_alert")
        payload = provider.build_payload(Outgoing(
            "+919876543210", "announcement", template_name=""))
        self.assertEqual(payload["type"], "text")
        self.assertEqual(payload["text"]["body"], "announcement")

    def test_cloud_provider_requires_credentials(self):
        with self.assertRaises(RuntimeError):
            create_app({"TESTING": True, "WHATSAPP_PROVIDER": "cloud_api", "WHATSAPP_TOKEN": "",
                        "DATABASE": os.path.join(tempfile.gettempdir(), "x.sqlite3")})


if __name__ == "__main__":
    unittest.main()
