"""Admin timetable management and teacher class scoping."""
import os
import re
import tempfile
import unittest
from datetime import datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import create_app
from app.db import get_db
from app.security import hash_password
from app.utils import local_today, utcnow


class TimetableTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "DATABASE": os.path.join(self.directory.name, "timetable.sqlite3"),
            "SECRET_KEY": "test-key",
        })
        self.client = self.app.test_client()
        with self.app.app_context():
            db = get_db()
            for username, role in (
                ("admin", "admin"), ("teacher-a", "teacher"),
                ("teacher-b", "teacher"), ("viewer", "viewer"),
            ):
                db.execute(
                    """INSERT INTO users (username, full_name, password_hash, role, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (username, username.title(), hash_password("password123"), role, utcnow()),
                )
            db.execute("INSERT INTO classes (name) VALUES ('7-A'), ('8-B')")
            db.commit()
            self.teacher_a_id = db.execute(
                "SELECT id FROM users WHERE username = 'teacher-a'"
            ).fetchone()[0]
            self.teacher_b_id = db.execute(
                "SELECT id FROM users WHERE username = 'teacher-b'"
            ).fetchone()[0]
            self.class_a_id = db.execute(
                "SELECT id FROM classes WHERE name = '7-A'"
            ).fetchone()[0]
            self.class_b_id = db.execute(
                "SELECT id FROM classes WHERE name = '8-B'"
            ).fetchone()[0]
            for class_id, roll, name in (
                (self.class_a_id, "1", "Asha"),
                (self.class_b_id, "1", "Ben"),
            ):
                db.execute(
                    """INSERT INTO students
                       (class_id, roll_no, name, guardian_phone, created_at)
                       VALUES (?, ?, ?, '+919000000001', ?)""",
                    (class_id, roll, name, utcnow()),
                )
            db.commit()

    def tearDown(self):
        self.directory.cleanup()

    def _login(self, username, client=None):
        client = client or self.client
        html = client.get("/login").get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        token = re.search(r'name="captcha_token" value="([^"]+)"', html).group(1)
        left, right = re.search(r"Security check: (\d+) - (\d+) =", html).groups()
        return client.post("/login", data={
            "csrf_token": csrf,
            "captcha_token": token,
            "captcha_answer": str(int(left) - int(right)),
            "username": username,
            "password": "password123",
        })

    def _post_timetable(self, data, client=None):
        client = client or self.client
        html = client.get("/").get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return client.post("/timetable/new", data={"csrf_token": csrf, **data})

    def _entry(self, class_id, teacher_id, **overrides):
        return {
            "class_id": str(class_id),
            "teacher_id": str(teacher_id),
            "weekday": str(local_today(self.app.config["TIMEZONE"]).weekday()),
            "start_time": "09:00",
            "end_time": "10:00",
            "subject": "Mathematics",
            "room": "Room 1",
            **overrides,
        }

    def test_admin_assigns_classes_and_teacher_sees_only_own_schedule(self):
        self.assertEqual(self._login("admin").status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_a_id, self.teacher_a_id)).status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_b_id, self.teacher_b_id)).status_code, 302)

        admin_page = self.client.get("/timetable/").get_data(as_text=True)
        self.assertIn("Add a timetable entry", admin_page)
        self.assertIn("7-A", admin_page)
        self.assertIn("8-B", admin_page)

        teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-a", teacher).status_code, 302)
        teacher_page = teacher.get("/timetable/").get_data(as_text=True)
        self.assertIn("7-A", teacher_page)
        self.assertNotIn("8-B", teacher_page)
        self.assertNotIn("Add a timetable entry", teacher_page)

        dashboard = teacher.get("/").get_data(as_text=True)
        self.assertIn("Today's classes", dashboard)
        self.assertIn("Take attendance", dashboard)
        self.assertNotIn("Start attendance", dashboard)
        self.assertIn("7-A", dashboard)
        self.assertIn("Mathematics", dashboard)
        self.assertNotIn("8-B", dashboard)
        self.assertNotIn("Ben", dashboard)

    def test_timetable_management_is_admin_only_and_rejects_overlaps(self):
        self.assertEqual(self._login("admin").status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_a_id, self.teacher_a_id)).status_code, 302)

        overlap = self._post_timetable(
            self._entry(self.class_a_id, self.teacher_b_id,
                        start_time="09:30", end_time="10:30"))
        self.assertEqual(overlap.status_code, 302)
        self.assertIn(b"already has a timetable entry", self.client.get("/timetable/").data)
        with self.app.app_context():
            self.assertEqual(get_db().execute(
                "SELECT COUNT(*) FROM class_timetable"
            ).fetchone()[0], 1)

        teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-a", teacher).status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_b_id, self.teacher_a_id), client=teacher).status_code, 403)

        viewer = self.app.test_client()
        self.assertEqual(self._login("viewer", viewer).status_code, 302)
        self.assertEqual(viewer.get("/timetable/").status_code, 403)

    def test_unassigned_teacher_dashboard_has_no_classes(self):
        self.assertEqual(self._login("teacher-a").status_code, 302)
        dashboard = self.client.get("/").get_data(as_text=True)
        self.assertIn("No allocated classes yet.", dashboard)
        self.assertNotIn("7-A", dashboard)
        self.assertNotIn("8-B", dashboard)

    def test_teacher_attendance_is_limited_to_today_timetable_classes(self):
        self.assertEqual(self._login("admin").status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_a_id, self.teacher_a_id)).status_code, 302)
        today = local_today(self.app.config["TIMEZONE"]).isoformat()
        csrf = re.search(
            r'name="csrf_token" value="([^"]+)"',
            self.client.get("/attendance/new").get_data(as_text=True),
        ).group(1)
        self.assertEqual(self.client.post("/attendance/new", data={
            "csrf_token": csrf, "class_id": str(self.class_a_id),
            "session_date": today, "title": "Period 1",
        }).status_code, 302)
        with self.app.app_context():
            session_id = get_db().execute(
                "SELECT id FROM attendance_sessions WHERE title = 'Period 1'"
            ).fetchone()[0]

        teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-a", teacher).status_code, 302)
        attendance = teacher.get("/attendance/").get_data(as_text=True)
        self.assertIn("7-A", attendance)
        self.assertNotIn("8-B", attendance)
        self.assertIn("Not scheduled now", attendance)
        with teacher.session_transaction() as session:
            teacher_csrf = session["_csrf"]
        self.assertEqual(teacher.get(f"/attendance/{session_id}").status_code, 403)
        self.assertEqual(teacher.post(
            f"/attendance/{session_id}/save",
            data={"csrf_token": teacher_csrf, "status_1": "present"},
        ).status_code, 403)
        scheduled_now = datetime.combine(
            local_today(self.app.config["TIMEZONE"]), time(9, 30),
            ZoneInfo(self.app.config["TIMEZONE"]),
        )
        with patch("app.attendance.routes.local_now", return_value=scheduled_now):
            self.assertEqual(teacher.get(f"/attendance/{session_id}").status_code, 200)

        other_teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-b", other_teacher).status_code, 302)
        self.assertEqual(other_teacher.get(f"/attendance/{session_id}").status_code, 403)
        with other_teacher.session_transaction() as session:
            csrf = session["_csrf"]
        self.assertEqual(other_teacher.post(
            f"/attendance/{session_id}/save",
            data={"csrf_token": csrf, "status_1": "present"},
        ).status_code, 403)
        self.assertEqual(other_teacher.post(
            f"/attendance/{session_id}/finalize",
            data={"csrf_token": csrf},
        ).status_code, 403)

        self.assertEqual(teacher.get("/attendance/new").status_code, 403)
        teacher_csrf = re.search(
            r'name="csrf_token" value="([^"]+)"',
            teacher.get("/attendance/").get_data(as_text=True),
        ).group(1)
        self.assertEqual(teacher.post("/attendance/new", data={
            "csrf_token": teacher_csrf, "class_id": str(self.class_b_id),
            "session_date": today,
        }).status_code, 403)
        with self.app.app_context():
            self.assertEqual(get_db().execute(
                "SELECT COUNT(*) FROM attendance_sessions"
            ).fetchone()[0], 1)

    def test_teacher_can_open_todays_sheet_from_time_ordered_class_list(self):
        self.assertEqual(self._login("admin").status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_a_id, self.teacher_a_id, start_time="09:00")
        ).status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_b_id, self.teacher_a_id,
                        start_time="11:00", end_time="12:00")
        ).status_code, 302)

        teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-a", teacher).status_code, 302)
        local_today_date = local_today(self.app.config["TIMEZONE"])
        scheduled_now = datetime.combine(
            local_today_date, time(9, 30), ZoneInfo(self.app.config["TIMEZONE"]))
        with patch("app.attendance.routes.local_now", return_value=scheduled_now):
            page = teacher.get("/attendance/").get_data(as_text=True)
        self.assertLess(page.index("7-A"), page.index("8-B"))
        self.assertIn("Take attendance", page)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)

        with patch("app.attendance.routes.local_now", return_value=datetime.combine(
                local_today_date, time(8, 59), ZoneInfo(self.app.config["TIMEZONE"]))):
            self.assertEqual(teacher.post(
                f"/attendance/today/{self.class_a_id}/take",
                data={"csrf_token": csrf},
            ).status_code, 403)

        with patch("app.attendance.routes.local_now", return_value=scheduled_now):
            response = teacher.post(
                f"/attendance/today/{self.class_a_id}/take",
                data={"csrf_token": csrf},
            )
            self.assertEqual(response.status_code, 302)
            self.assertRegex(response.headers["Location"], r"/attendance/\d+$")
            sheet = teacher.get(response.headers["Location"]).get_data(as_text=True)
        self.assertIn("7-A", sheet)
        self.assertIn("Mark all present", sheet)

        other_teacher = self.app.test_client()
        self.assertEqual(self._login("teacher-b", other_teacher).status_code, 302)
        csrf = re.search(
            r'name="csrf_token" value="([^"]+)"',
            other_teacher.get("/attendance/").get_data(as_text=True),
        ).group(1)
        self.assertEqual(other_teacher.post(
            f"/attendance/today/{self.class_a_id}/take",
            data={"csrf_token": csrf},
        ).status_code, 403)

    def test_staff_overlap_requires_admin_confirmation(self):
        self.assertEqual(self._login("admin").status_code, 302)
        self.assertEqual(self._post_timetable(
            self._entry(self.class_a_id, self.teacher_a_id)
        ).status_code, 302)

        response = self._post_timetable(
            self._entry(self.class_b_id, self.teacher_a_id,
                        start_time="09:30", end_time="10:30")
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"This staff member is already assigned", response.data)
        self.assertIn(b"Schedule anyway", response.data)
        self.assertIn(b"schedule-confirm-cancel", response.data)
        with self.app.app_context():
            self.assertEqual(get_db().execute(
                "SELECT COUNT(*) FROM class_timetable"
            ).fetchone()[0], 1)
        csrf = re.search(
            rb'name="csrf_token" value="([^"]+)"', response.data
        ).group(1).decode()
        confirmed = self.client.post("/timetable/new", data={
            "csrf_token": csrf,
            "class_id": str(self.class_b_id),
            "teacher_id": str(self.teacher_a_id),
            "weekday": str(local_today(self.app.config["TIMEZONE"]).weekday()),
            "start_time": "09:30",
            "end_time": "10:30",
            "subject": "Mathematics",
            "room": "Room 1",
            "confirm_overlap": "1",
        })
        self.assertEqual(confirmed.status_code, 302)
        with self.app.app_context():
            self.assertEqual(get_db().execute(
                "SELECT COUNT(*) FROM class_timetable"
            ).fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
