"""Tests for recovery, student voice, profile photos, and the admin dashboard."""
import os
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from io import BytesIO

from app import _persistent_session_secret, create_app
from app.db import _ensure_profile_columns, get_db
from app.notifications.whatsapp import SendResult
from app.security import hash_password
from app.utils import local_today, utcnow


class FakeRecoveryProvider:
    name = "cloud_api"

    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)
        return SendResult(ok=True, message_id=f"reset-{len(self.sent)}")


class PortalExtensionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "DATABASE": os.path.join(self.directory.name, "attendance.sqlite3"),
            "SECRET_KEY": "test-key",
            "WHATSAPP_PROVIDER": "cloud_api",
            "WHATSAPP_TOKEN": "test-token",
            "WHATSAPP_PHONE_NUMBER_ID": "test-number",
            "PASSWORD_RESET_OTP_TEMPLATE_NAME": "password_reset_code",
            "PASSWORD_RESET_OTP_MINUTES": 10,
        })
        self.provider = FakeRecoveryProvider()
        self.app.extensions["whatsapp_provider"] = self.provider
        with self.app.app_context():
            db = get_db()
            for username, role, phone in (
                ("admin", "admin", "+919000000001"),
                ("teacher", "teacher", "+919000000002"),
                ("viewer", "viewer", "+919000000003"),
            ):
                db.execute(
                    """INSERT INTO users
                       (username, full_name, password_hash, role, phone, email, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (username, username.title(), hash_password("password123"), role, phone,
                     f"{username}@school.example", utcnow()),
                )
            db.execute("INSERT INTO classes (name) VALUES ('8-A')")
            for roll, name, phone in (
                ("1", "Asha", "+919000000011"),
                ("2", "Ben", "+919000000012"),
                ("3", "Chitra", "+919000000013"),
            ):
                db.execute(
                    """INSERT INTO students
                       (class_id, roll_no, name, guardian_name, guardian_phone, phone, created_at)
                       VALUES (1, ?, ?, ?, ?, ?, ?)""",
                    (roll, name, f"Parent of {name}", "+919000000020", phone, utcnow()),
                )
            for username, account_type, student_id in (
                ("student-a", "student", 1),
                ("parent-a", "parent", 1),
            ):
                db.execute(
                    """INSERT INTO portal_accounts
                       (student_id, account_type, username, password_hash, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (student_id, account_type, username, hash_password("password123"), utcnow()),
                )
            db.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        self.directory.cleanup()

    def test_local_session_secret_is_reused_between_app_starts(self):
        with tempfile.TemporaryDirectory() as instance_path:
            first = _persistent_session_secret(instance_path)
            second = _persistent_session_secret(instance_path)
        self.assertEqual(first, second)
        self.assertGreaterEqual(len(first), 64)

    @staticmethod
    def _csrf(html):
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        if match is None:
            raise AssertionError("Page did not render a CSRF token.")
        return match.group(1)

    def _post(self, client, path, data, token_path=None, **kwargs):
        token_path = token_path or path
        page = client.get(token_path)
        payload = dict(data)
        payload["csrf_token"] = self._csrf(page.get_data(as_text=True))
        return client.post(path, data=payload, **kwargs)

    def _login(self, client, path, username, password):
        page = client.get(path).get_data(as_text=True)
        csrf = self._csrf(page)
        captcha_token = re.search(r'name="captcha_token" value="([^"]+)"', page).group(1)
        left, right = re.search(r"Security check: (\d+) - (\d+) =", page).groups()
        return client.post(path, data={
            "csrf_token": csrf,
            "username": username,
            "password": password,
            "captcha_token": captcha_token,
            "captcha_answer": str(int(left) - int(right)),
        })

    def test_password_reset_works_for_staff_student_and_parent(self):
        cases = (
            ("staff", "admin", "+919000000001", "/login"),
            ("student", "student-a", "+919000000011", "/portal/student/login"),
            ("parent", "parent-a", "+919000000020", "/portal/parent/login"),
        )
        for account_type, username, phone, login_path in cases:
            with self.subTest(account_type=account_type):
                client = self.app.test_client()
                request_path = f"/password-reset/{account_type}"
                response = self._post(client, request_path, {"username": username, "phone": phone})
                self.assertEqual(response.status_code, 302)
                code = self.provider.sent[-1].template_params[0]
                response = self._post(
                    client,
                    f"{request_path}/verify",
                    {"otp": code, "new_password": "updated-pass-456",
                     "confirm_password": "updated-pass-456"},
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(self._login(client, login_path, username, "updated-pass-456").status_code, 302)

    def test_staff_student_and_parent_sessions_refresh_across_portal_pages(self):
        self.assertEqual(
            self.app.config["PERMANENT_SESSION_LIFETIME"], timedelta(days=30)
        )
        self.assertTrue(self.app.config["SESSION_REFRESH_EACH_REQUEST"])

        def assert_cookie_is_refreshed(response):
            cookie = response.headers.get("Set-Cookie", "")
            expires = re.search(r"Expires=([^;]+)", cookie)
            self.assertIsNotNone(expires)
            expiry_time = parsedate_to_datetime(expires.group(1))
            self.assertGreater(
                expiry_time, datetime.now(timezone.utc) + timedelta(days=29)
            )

        cases = (
            ("staff", "/login", "teacher", ("/", "/attendance/", "/students/")),
            ("student", "/portal/student/login", "student-a",
             ("/portal/", "/portal/feedback", "/portal/complaints")),
            ("parent", "/portal/parent/login", "parent-a", ("/portal/", "/portal/")),
        )
        for account_type, login_path, username, pages in cases:
            with self.subTest(account_type=account_type):
                client = self.app.test_client()
                login = self._login(client, login_path, username, "password123")
                self.assertEqual(login.status_code, 302)
                assert_cookie_is_refreshed(login)
                for path in pages:
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200, path)
                    assert_cookie_is_refreshed(response)

    def test_password_reset_is_generic_for_unknown_accounts(self):
        response = self._post(
            self.client,
            "/password-reset/staff",
            {"username": "not-a-user", "phone": "+919000000099"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("If those details match an active account", response.get_data(as_text=True))
        self.assertEqual(self.provider.sent, [])

    def test_password_reset_rejects_wrong_expired_and_replayed_codes(self):
        client = self.app.test_client()
        request_path = "/password-reset/staff"
        self._post(client, request_path, {"username": "admin", "phone": "+919000000001"})
        code = self.provider.sent[-1].template_params[0]
        wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"
        response = self._post(
            client, f"{request_path}/verify",
            {"otp": wrong_code, "new_password": "updated-pass-456",
             "confirm_password": "updated-pass-456"},
        )
        self.assertEqual(response.status_code, 200)
        response = self._post(
            client, f"{request_path}/verify",
            {"otp": code, "new_password": "updated-pass-456",
             "confirm_password": "updated-pass-456"},
        )
        self.assertEqual(response.status_code, 302)
        csrf = self._csrf(client.get(request_path).get_data(as_text=True))
        replay = client.post(f"{request_path}/verify", data={
            "csrf_token": csrf, "otp": code, "new_password": "replayed-pass-456",
            "confirm_password": "replayed-pass-456",
        })
        self.assertEqual(replay.status_code, 302)
        self.assertIn(request_path, replay.headers["Location"])

        expired_client = self.app.test_client()
        self._post(
            expired_client, request_path,
            {"username": "admin", "phone": "+919000000001"},
        )
        expired_code = self.provider.sent[-1].template_params[0]
        with self.app.app_context():
            get_db().execute(
                "UPDATE password_reset_otps SET expires_at = '2000-01-01T00:00:00+00:00' "
                "WHERE challenge_hash = (SELECT challenge_hash FROM password_reset_otps "
                "ORDER BY id DESC LIMIT 1)"
            )
            get_db().commit()
        expired = self._post(
            expired_client, f"{request_path}/verify",
            {"otp": expired_code, "new_password": "expired-pass-456",
             "confirm_password": "expired-pass-456"},
        )
        self.assertEqual(expired.status_code, 200)

    def test_login_captcha_is_required_and_single_use(self):
        page = self.client.get("/login").get_data(as_text=True)
        csrf = self._csrf(page)
        token = re.search(r'name="captcha_token" value="([^"]+)"', page).group(1)
        left, right = re.search(r"Security check: (\d+) - (\d+) =", page).groups()
        answer = str(int(left) - int(right))
        self.assertGreaterEqual(int(left), 2)
        self.assertLessEqual(int(left), 9)
        self.assertGreaterEqual(int(right), 1)
        self.assertLess(int(right), int(left))
        self.assertEqual(len(answer), 1)
        invalid = self.client.post("/login", data={
            "csrf_token": csrf, "username": "admin", "password": "password123",
            "captcha_token": token, "captcha_answer": "999",
        })
        self.assertEqual(invalid.status_code, 200)
        with self.app.app_context():
            failed_attempts = get_db().execute(
                "SELECT failed_attempts FROM users WHERE username = 'admin'"
            ).fetchone()[0]
        self.assertEqual(failed_attempts, 0)
        replay = self.client.post("/login", data={
            "csrf_token": csrf, "username": "admin", "password": "password123",
            "captcha_token": token, "captcha_answer": answer,
        })
        self.assertEqual(replay.status_code, 200)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_feedback_and_complaints_have_student_and_admin_boundaries(self):
        teacher = self.app.test_client()
        self.assertEqual(self._login(teacher, "/login", "teacher", "password123").status_code, 302)
        response = self._post(
            teacher, "/feedback/",
            {"question": "What would improve your learning?", "class_id": ""},
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            question_id = get_db().execute(
                "SELECT id FROM feedback_questions WHERE question = ?",
                ("What would improve your learning?",),
            ).fetchone()[0]

        student = self.app.test_client()
        self.assertEqual(self._login(
            student, "/portal/student/login", "student-a", "password123"
        ).status_code, 302)
        self.assertEqual(student.get("/portal/feedback").status_code, 200)
        response = self._post(
            student, "/portal/feedback",
            {"question_id": str(question_id), "response": "More practice examples would help."},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(teacher.get(f"/feedback/{question_id}/responses").status_code, 403)

        parent = self.app.test_client()
        self.assertEqual(self._login(
            parent, "/portal/parent/login", "parent-a", "password123"
        ).status_code, 302)
        self.assertEqual(parent.get("/portal/feedback").status_code, 403)
        self.assertEqual(parent.get("/portal/complaints").status_code, 403)

        response = self._post(
            student, "/portal/complaints",
            {"subject": "Classroom issue", "message": "Please review the classroom concern."},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(teacher.get("/complaints/").status_code, 403)

        admin = self.app.test_client()
        self.assertEqual(self._login(admin, "/login", "admin", "password123").status_code, 302)
        feedback = admin.get(f"/feedback/{question_id}/responses")
        self.assertEqual(feedback.status_code, 200)
        self.assertIn("More practice examples would help.", feedback.get_data(as_text=True))
        complaints = admin.get("/complaints/")
        self.assertEqual(complaints.status_code, 200)
        self.assertIn("Classroom issue", complaints.get_data(as_text=True))

    def test_dashboard_summarizes_finalized_attendance_and_teacher_contacts(self):
        with self.app.app_context():
            db = get_db()
            db.execute(
                """INSERT INTO attendance_sessions
                   (class_id, session_date, title, status, created_by, created_at)
                   VALUES (1, ?, 'Full day', 'finalized', 1, ?)""",
                (local_today(self.app.config["TIMEZONE"]).isoformat(), utcnow()),
            )
            for student_id, status in ((1, "present"), (2, "late"), (3, "absent")):
                db.execute(
                    """INSERT INTO attendance_records
                       (session_id, student_id, status, marked_by, marked_at)
                       VALUES (1, ?, ?, 1, ?)""",
                    (student_id, status, utcnow()),
                )
            db.commit()
        self.assertEqual(self._login(self.client, "/login", "admin", "password123").status_code, 302)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn('aria-label="Present or late: 2 attendance marks"', page)
        self.assertIn('aria-label="Absent: 1 attendance marks"', page)
        self.assertIn("teacher@school.example", page)

    def test_profile_columns_migrate_legacy_database(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
            connection.execute("CREATE TABLE students (id INTEGER PRIMARY KEY)")
            _ensure_profile_columns(connection)
            for table in ("users", "students"):
                columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
                self.assertTrue({"phone", "email", "photo_key"}.issubset(columns))
        finally:
            connection.close()

    def test_staff_profile_photo_upload_is_private_and_served_as_image(self):
        self.assertEqual(self._login(self.client, "/login", "admin", "password123").status_code, 302)
        page = self.client.get("/users/new")
        payload = {
            "csrf_token": self._csrf(page.get_data(as_text=True)),
            "username": "new-teacher",
            "full_name": "New Teacher",
            "role": "teacher",
            "phone": "9000000099",
            "email": "new.teacher@school.example",
            "password": "password456",
            "photo": (BytesIO(b"\x89PNG\r\n\x1a\nprofile-image"), "profile.png"),
        }
        response = self.client.post(
            "/users/new", data=payload, content_type="multipart/form-data"
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user_id = get_db().execute(
                "SELECT id FROM users WHERE username = 'new-teacher'"
            ).fetchone()[0]
        photo = self.client.get(f"/users/{user_id}/photo")
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.mimetype, "image/png")
        photo.close()
        viewer = self.app.test_client()
        self.assertEqual(self._login(viewer, "/login", "viewer", "password123").status_code, 302)
        self.assertEqual(viewer.get(f"/users/{user_id}/photo").status_code, 403)


if __name__ == "__main__":
    unittest.main()
