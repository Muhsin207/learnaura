"""Tests for the professional-edition features. Run: python -m unittest discover -s tests -v"""
import os
import re
import sqlite3
import tempfile
import unittest

from werkzeug.security import generate_password_hash

from app import create_app
from app.db import get_db
from app.students.importer import import_students


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATABASE": os.path.join(self.dir.name, "t.sqlite3"),
                               "SECRET_KEY": "test"})
        with self.app.app_context():
            db = get_db()
            for name, role in (("admin", "admin"), ("teach", "teacher"), ("view", "viewer")):
                db.execute("INSERT INTO users (username, full_name, password_hash, role, created_at) "
                           "VALUES (?, ?, ?, ?, '2026-01-01')",
                           (name, name.title(), generate_password_hash("password123"), role))
            db.execute("INSERT INTO classes (name) VALUES ('7B')")
            db.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        self.dir.cleanup()

    def token(self, path="/login"):
        html = self.client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def login(self, username="admin", password="password123"):
        html = self.client.get("/login").get_data(as_text=True)
        challenge = re.search(r'name="captcha_token" value="([^"]+)"', html)
        question = re.search(r"Security check: (\d+) - (\d+) =", html)
        return self.client.post("/login", data={
            "username": username,
            "password": password,
            "csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', html).group(1),
            "captcha_token": challenge.group(1),
            "captcha_answer": str(int(question.group(1)) - int(question.group(2))),
            "next": "",
        })

    def post(self, path, data=None, token_from="/", **kw):
        data = dict(data or {})
        data["csrf_token"] = self.token(token_from)
        return self.client.post(path, data=data, **kw)


class PasswordChange(Base):
    def test_requires_login(self):
        self.assertEqual(self.client.get("/account/password").status_code, 302)

    def test_change_password_works_and_old_one_stops_working(self):
        self.login()
        r = self.post("/account/password", {"current_password": "password123",
                      "new_password": "newpass456", "confirm_password": "newpass456"},
                      token_from="/account/password")
        self.assertEqual(r.status_code, 302)
        self.client.post("/logout", data={"csrf_token": self.token("/")})
        self.assertEqual(self.login(password="password123").status_code, 200)   # rejected: re-shows form
        self.assertEqual(self.login(password="newpass456").status_code, 302)

    def test_rejects_wrong_current_short_and_mismatch(self):
        self.login()
        for current, new, confirm in (("wrong", "newpass456", "newpass456"),
                                      ("password123", "short", "short"),
                                      ("password123", "newpass456", "different1")):
            r = self.post("/account/password", {"current_password": current, "new_password": new,
                          "confirm_password": confirm}, token_from="/account/password")
            self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            from werkzeug.security import check_password_hash
            row = get_db().execute("SELECT password_hash FROM users WHERE username='admin'").fetchone()
            self.assertTrue(check_password_hash(row[0], "password123"))


class CsvImport(Base):
    def run_import(self, text):
        with self.app.app_context():
            return import_students(get_db(), text, "91")

    def test_imports_creates_class_and_normalizes_phone(self):
        r = self.run_import("class,roll_no,name,guardian_name,guardian_phone\n"
                            "7B,1,Aarav,Rakesh,9876543210\n8A,1,Meera,,+919876500000\n")
        self.assertEqual((r["created"], r["classes_created"], r["error_count"]), (2, 1, 0))
        with self.app.app_context():
            phone = get_db().execute("SELECT guardian_phone FROM students WHERE name='Aarav'").fetchone()[0]
        self.assertEqual(phone, "+919876543210")

    def test_all_or_nothing_on_errors(self):
        r = self.run_import("class,roll_no,name,guardian_phone\n7B,1,Good,9876543210\n7B,2,Bad,123\n7B,1,Dup,9876543211\n")
        self.assertEqual(r["error_count"], 2)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM students").fetchone()[0], 0)

    def test_reupload_skips_existing(self):
        text = "class,roll_no,name,guardian_phone\n7B,1,Aarav,9876543210\n"
        self.run_import(text)
        r = self.run_import(text)
        self.assertEqual((r["created"], r["skipped"], r["error_count"]), (0, 1, 0))

    def test_class_match_is_case_insensitive(self):
        r = self.run_import("class,roll_no,name,guardian_phone\n7b,1,Aarav,9876543210\n")
        self.assertEqual(r["classes_created"], 0)

    def test_missing_columns_and_aliases(self):
        self.assertTrue(self.run_import("name,phone\nA,1\n")["error_count"])
        ok = self.run_import("Class,Roll,Student Name,WhatsApp\n7B,5,Zoya,9876543210\n")
        self.assertEqual(ok["created"], 1)

    def test_upload_endpoint_and_permissions(self):
        self.login("teach")
        self.assertEqual(self.client.get("/students/import").status_code, 403)
        self.client.post("/logout", data={"csrf_token": self.token("/")})
        self.login("admin")
        import io
        data = {"csrf_token": self.token("/students/import"),
                "file": (io.BytesIO(b"class,roll_no,name,guardian_phone\n7B,9,Kabir,9876543210\n"), "s.csv")}
        r = self.client.post("/students/import", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM students WHERE name='Kabir'").fetchone()[0], 1)


class Reports(Base):
    def seed(self):
        with self.app.app_context():
            db = get_db()
            db.execute("INSERT INTO students (class_id, roll_no, name, guardian_phone, created_at) VALUES "
                       "(1,'1','Aarav','+919876543210','x'), (1,'2','=EVIL()','+919876543211','x')")
            for day, status in (("2026-11-02", "finalized"), ("2026-11-03", "finalized"), ("2026-11-04", "open")):
                db.execute("INSERT INTO attendance_sessions (class_id, session_date, title, status, created_by, created_at) "
                           "VALUES (1, ?, 'Full day', ?, 1, 'x')", (day, status))
            rows = [(1, 1, "present"), (1, 2, "absent"), (2, 1, "late"), (2, 2, "absent"), (3, 1, "absent")]
            for sid, stid, st in rows:
                db.execute("INSERT INTO attendance_records (session_id, student_id, status, marked_by, marked_at) "
                           "VALUES (?, ?, ?, 1, 'x')", (sid, stid, st))
            db.commit()

    def test_percentages_ignore_open_sessions(self):
        self.seed()
        from app.reports.service import build_report
        with self.app.app_context():
            rows = build_report(get_db(), "2026-11-01", "2026-11-30")
        by = {r["name"]: r for r in rows}
        self.assertEqual(by["Aarav"]["percent"], 100.0)     # present + late; open-session absence ignored
        self.assertEqual(by["=EVIL()"]["percent"], 0.0)

    def test_page_and_csv_export_is_formula_safe(self):
        self.seed()
        self.login("view")                                   # viewers may read reports
        page = self.client.get("/reports/?start=2026-11-01&end=2026-11-30")
        self.assertEqual(page.status_code, 200)
        csv_resp = self.client.get("/reports/?start=2026-11-01&end=2026-11-30&export=csv")
        self.assertEqual(csv_resp.mimetype, "text/csv")
        body = csv_resp.get_data(as_text=True)
        self.assertIn("'=EVIL()", body)
        self.assertNotIn(",=EVIL()", body)

    def test_requires_login(self):
        self.assertEqual(self.client.get("/reports/").status_code, 302)


class Platform(Base):
    def test_health_endpoint_needs_no_login(self):
        r = self.client.get("/health")
        self.assertEqual((r.status_code, r.get_json()), (200, {"status": "ok"}))

    def test_csp_header_and_no_inline_script(self):
        self.login()
        r = self.client.get("/")
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        self.assertNotRegex(r.get_data(as_text=True), r"<script(?![^>]*\bsrc=)")
        for path in ("/attendance/", "/students/", "/reports/", "/notifications/", "/users/"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("onclick=", html)
            self.assertNotIn("onchange=", html)

    def test_staff_navigation_is_ordered_inside_left_menu(self):
        self.login()
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('<details class="nav-menu">', html)
        self.assertIn('<summary class="nav-toggle" aria-label="Toggle navigation">', html)
        self.assertIn('<span class="nav-toggle-label">Menu</span>', html)
        nav = re.search(r'<nav aria-label="Main navigation">(.*?)</nav>', html, re.S).group(1)
        labels = ("Attendance", "Students", "Classes", "Study materials", "Online tests", "Class tests",
                  "Portal access", "Reports", "WhatsApp log", "Parent messages", "Users")
        positions = [nav.index(f">{label}</a>") for label in labels]
        self.assertEqual(positions, sorted(positions))

    def test_signed_in_home_has_welcome_overview_and_quick_links(self):
        response = self.login()
        self.assertEqual(response.headers["Location"], "/")
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Welcome back, Admin</h1>", html)
        self.assertIn("Active students", html)
        self.assertIn("Quick access", html)
        self.assertIn("Study materials", html)
        self.assertIn("Portal access", html)
        self.assertIn("Today's sessions", html)

    def test_backup_command_creates_valid_copy(self):
        target = os.path.join(self.dir.name, "copy.sqlite3")
        result = self.app.test_cli_runner().invoke(args=["backup", "--to", target])
        self.assertEqual(result.exit_code, 0, result.output)
        conn = sqlite3.connect(target)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 3)
        finally:
            conn.close()

    def test_mark_page_has_live_counts(self):
        self.login()
        with self.app.app_context():
            get_db().execute("INSERT INTO attendance_sessions (class_id, session_date, created_by, created_at) VALUES (1,'2026-11-02',1,'x')")
            get_db().commit()
        html = self.client.get("/attendance/1").get_data(as_text=True)
        self.assertIn('id="c-present"', html)
        self.assertIn("data-confirm", html)


if __name__ == "__main__":
    unittest.main()
