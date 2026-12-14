import io
import os
import re
import tempfile
import unittest
import base64
from datetime import timedelta

from app import create_app
from app.db import get_db
from app.notifications.whatsapp import SendResult
from app.profile_media import save_profile_photo
from app.security import hash_password
from app.utils import local_now, utcnow
from werkzeug.datastructures import FileStorage


class FakeInviteProvider:
    name = "cloud_api"

    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)
        return SendResult(ok=True, message_id=f"invite-{len(self.sent)}")


class AcademicPortalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.directory.name, "portal.sqlite3")
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.db_path,
            "SECRET_KEY": "test-key",
            "PORTAL_BASE_URL": "https://school.example",
            "WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME": "portal_invite",
        })
        self.provider = FakeInviteProvider()
        self.app.extensions["whatsapp_provider"] = self.provider
        self.client = self.app.test_client()
        with self.app.app_context():
            db = get_db()
            for username, role in (("admin", "admin"), ("teacher", "teacher"), ("viewer", "viewer")):
                db.execute(
                    "INSERT INTO users (username, full_name, password_hash, role, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (username, username.title(), hash_password("password123"), role, utcnow()),
                )
            db.execute("INSERT INTO classes (name) VALUES ('8-A')")
            db.execute("INSERT INTO classes (name) VALUES ('8-B')")
            for class_id, roll, name, phone in (
                (1, "1", "Asha", "+919000000001"),
                (1, "2", "Ben", "+919000000002"),
                (2, "1", "Chitra", "+919000000003"),
            ):
                db.execute(
                    """INSERT INTO students
                       (class_id, roll_no, name, guardian_name, guardian_phone, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (class_id, roll, name, f"Parent of {name}", phone, utcnow()),
                )
            db.commit()

    def tearDown(self):
        self.directory.cleanup()

    def token(self, client=None, path="/login"):
        client = client or self.client
        html = client.get(path).get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def post(self, path, data=None, client=None, token_path="/login", **kwargs):
        client = client or self.client
        payload = dict(data or {})
        if path in ("/login", "/portal/student/login", "/portal/parent/login"):
            html = client.get(token_path).get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', html)
            challenge = re.search(r'name="captcha_token" value="([^"]+)"', html)
            question = re.search(r"Security check: (\d+) - (\d+) =", html)
            payload.update({
                "csrf_token": csrf.group(1),
                "captcha_token": challenge.group(1),
                "captcha_answer": str(int(question.group(1)) - int(question.group(2))),
            })
        else:
            payload["csrf_token"] = self.token(client, token_path)
        return client.post(path, data=payload, **kwargs)

    def login_staff(self, username="admin"):
        return self.post("/login", {"username": username, "password": "password123"})

    def add_portal_account(self, username, account_type, student_id=1):
        with self.app.app_context():
            db = get_db()
            db.execute(
                """INSERT INTO portal_accounts
                   (student_id, account_type, username, password_hash, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (student_id, account_type, username, hash_password("password123"), utcnow()),
            )
            db.commit()

    def test_portal_navigation_matches_staff_menu_and_login_transition_runs_once(self):
        staff = self.app.test_client()
        self.post(
            "/login", {"username": "admin", "password": "password123"},
            client=staff, token_path="/login",
        )
        staff_home = staff.get("/")
        self.assertIn(b'<details class="nav-menu">', staff_home.data)
        self.assertIn(b'data-login-loading', staff_home.data)
        self.assertIn(b'data-login-butterfly', staff_home.data)
        self.assertNotIn(b'data-login-loading', staff.get("/").data)

        self.add_portal_account("asha.student", "student", student_id=1)
        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student, token_path="/portal/student/login",
        )
        student_home = student.get("/portal/")
        self.assertIn(b'<details class="nav-menu portal-nav-menu">', student_home.data)
        for label in (b"Overview", b"Notifications", b"Video lessons",
                      b"Study materials", b"Online tests", b"Feedback", b"Complaints"):
            self.assertIn(label, student_home.data)
        self.assertNotIn(b"Notification settings", student_home.data)
        self.assertNotIn(b"Portal access", student_home.data)
        self.assertIn(b'data-login-loading', student_home.data)
        self.assertNotIn(b'data-login-loading', student.get("/portal/").data)

        self.add_portal_account("asha.parent", "parent", student_id=1)
        parent = self.app.test_client()
        self.post(
            "/portal/parent/login",
            {"username": "asha.parent", "password": "password123"},
            client=parent, token_path="/portal/parent/login",
        )
        parent_home = parent.get("/portal/")
        self.assertIn(b"Attendance", parent_home.data)
        self.assertIn(b"Test results", parent_home.data)
        self.assertNotIn(b"Online tests", parent_home.data)
        self.assertIn(b'data-login-loading', parent_home.data)

    def test_teacher_can_upload_documents_but_viewer_cannot(self):
        self.login_staff("teacher")
        response = self.post(
            "/study/materials",
            {
                "class_id": "1",
                "subject": "Science",
                "title": "Chapter notes",
                "file": (io.BytesIO(b"%PDF-1.7\nsample"), "notes.pdf"),
            },
            token_path="/study/materials",
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            document = get_db().execute("SELECT * FROM study_documents").fetchone()
            self.assertEqual(document["class_id"], 1)
            self.assertEqual(document["content_type"], "application/pdf")
        download = self.client.get("/study/documents/1/download")
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        download.close()

        viewer = self.app.test_client()
        self.post("/login", {"username": "viewer", "password": "password123"}, client=viewer)
        self.assertEqual(viewer.get("/study/materials").status_code, 403)

    def test_document_upload_rejects_mismatched_file_content(self):
        self.login_staff("teacher")
        response = self.post(
            "/study/materials",
            {
                "class_id": "1",
                "subject": "Science",
                "title": "Invalid notes",
                "file": (io.BytesIO(b"not a PDF"), "notes.pdf"),
            },
            token_path="/study/materials",
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM study_documents").fetchone()[0], 0)

    def test_teacher_creates_draft_saves_marks_and_publishes_to_linked_student(self):
        self.login_staff("teacher")
        created = self.post(
            "/study/tests/new",
            {"class_id": "1", "subject": "Math", "title": "Unit 1", "test_date": "2026-11-20",
             "max_marks": "20"},
            token_path="/study/tests/new",
        )
        self.assertEqual(created.status_code, 302)
        test_id = int(created.headers["Location"].rsplit("/", 1)[-1])
        self.assertEqual(self.post(
            f"/study/tests/{test_id}/publish", token_path=f"/study/tests/{test_id}"
        ).status_code, 302)
        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM class_tests WHERE id = ?", (test_id,)
            ).fetchone()[0]
        self.assertEqual(status, "draft")

        marks = self.post(
            f"/study/tests/{test_id}/marks",
            {"mark_1": "18", "mark_2": "16"},
            token_path=f"/study/tests/{test_id}",
        )
        self.assertEqual(marks.status_code, 302)
        published = self.post(
            f"/study/tests/{test_id}/publish", token_path=f"/study/tests/{test_id}"
        )
        self.assertEqual(published.status_code, 302)
        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM class_tests WHERE id = ?", (test_id,)
            ).fetchone()[0]
        self.assertEqual(status, "published")
        changed = self.post(
            f"/study/tests/{test_id}/marks", {"mark_1": "1", "mark_2": "1"},
            token_path=f"/study/tests/{test_id}",
        )
        self.assertEqual(changed.status_code, 302)
        with self.app.app_context():
            saved_scores = get_db().execute(
                "SELECT marks FROM test_marks WHERE test_id = ? ORDER BY student_id", (test_id,)
            ).fetchall()
        self.assertEqual([row["marks"] for row in saved_scores], [18, 16])

        self.add_portal_account("asha.student", "student")
        portal = self.app.test_client()
        self.post(
            "/portal/student/login", {"username": "asha.student", "password": "password123"},
            client=portal, token_path="/portal/student/login",
        )
        page = portal.get("/portal/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"18 / 20", page.data)
        self.assertNotIn(b"Ben", page.data)
        self.assertEqual(portal.get("/study/materials").status_code, 302)

    def test_teacher_publishes_online_test_student_attempts_once_and_staff_reviews_score(self):
        teacher = self.app.test_client()
        self.post("/login", {"username": "teacher", "password": "password123"},
                  client=teacher, token_path="/login")
        self.assertEqual(teacher.get("/study/online-tests").status_code, 200)
        scheduled_start = (local_now(self.app.config["TIMEZONE"]) + timedelta(minutes=5))
        created = self.post(
            "/study/online-tests/new",
            {"class_id": "1", "subject": "Math", "title": "Quick quiz",
             "instructions": "Choose the best answer.",
             "starts_at": scheduled_start.strftime("%Y-%m-%dT%H:%M"),
             "duration_minutes": "30"},
            client=teacher, token_path="/study/online-tests/new",
        )
        self.assertEqual(created.status_code, 302)
        quiz_id = int(created.headers["Location"].rsplit("/", 1)[-1])
        question = self.post(
            f"/study/online-tests/{quiz_id}/questions",
            {"prompt": "What is 2 + 2?", "option_a": "3", "option_b": "4",
             "option_c": "5", "option_d": "6", "correct_option": "B", "points": "2"},
            client=teacher, token_path=f"/study/online-tests/{quiz_id}",
        )
        self.assertEqual(question.status_code, 302)
        self.assertIn(b"Online tests", teacher.get("/study/online-tests").data)
        self.add_portal_account("asha.student", "student", student_id=1)
        published = self.post(
            f"/study/online-tests/{quiz_id}/publish",
            client=teacher, token_path=f"/study/online-tests/{quiz_id}",
        )
        self.assertEqual(published.status_code, 302)
        with self.app.app_context():
            get_db().execute(
                "UPDATE online_quizzes SET starts_at = ? WHERE id = ?",
                ((local_now(self.app.config["TIMEZONE"]) - timedelta(minutes=1)).isoformat(),
                 quiz_id),
            )
            get_db().commit()

        with self.app.app_context():
            question_id = get_db().execute(
                "SELECT id FROM online_quiz_questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()[0]
        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student, token_path="/portal/student/login",
        )
        quiz_list = student.get("/portal/quizzes")
        self.assertEqual(quiz_list.status_code, 200)
        self.assertIn(b"Quick quiz", quiz_list.data)
        self.assertIn(b"Online test scheduled", student.get("/portal/").data)
        self.assertIn(b"Online tests", student.get("/portal/").data)
        ready_page = student.get(f"/portal/quizzes/{quiz_id}")
        self.assertEqual(ready_page.status_code, 200)
        self.assertNotIn(b"What is 2 + 2?", ready_page.data)

        incomplete = self.post(
            f"/portal/quizzes/{quiz_id}", client=student,
            token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(incomplete.status_code, 302)
        with self.app.app_context():
            self.assertEqual(
                get_db().execute(
                    "SELECT COUNT(*) FROM online_quiz_attempts WHERE quiz_id = ?",
                    (quiz_id,),
                ).fetchone()[0],
                0,
            )

        started = self.post(
            f"/portal/quizzes/{quiz_id}",
            {"begin_test": "1", "fullscreen_confirmed": "1"},
            client=student, token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(started.status_code, 302)
        question_page = student.get(f"/portal/quizzes/{quiz_id}")
        self.assertIn(b"What is 2 + 2?", question_page.data)
        self.assertNotIn(b"Correct option", question_page.data)
        self.assertNotIn(b"correct_option", question_page.data)
        with self.app.app_context():
            self.assertEqual(
                get_db().execute(
                    "SELECT status FROM online_quiz_attempts WHERE quiz_id = ?",
                    (quiz_id,),
                ).fetchone()[0],
                "in_progress",
            )
        self.add_portal_account("asha.parent", "parent", student_id=1)
        parent = self.app.test_client()
        self.post(
            "/portal/parent/login",
            {"username": "asha.parent", "password": "password123"},
            client=parent, token_path="/portal/parent/login",
        )
        submission = self.post(
            f"/portal/quizzes/{quiz_id}",
            {f"answer_{question_id}": "B", "fullscreen_confirmed": "1"},
            client=student, token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(submission.status_code, 302)
        result = student.get(f"/portal/quizzes/{quiz_id}")
        self.assertIn(b"2 / 2", result.data)
        duplicate = self.post(
            f"/portal/quizzes/{quiz_id}",
            {f"answer_{question_id}": "A"},
            client=student, token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(duplicate.status_code, 302)
        with self.app.app_context():
            attempt = get_db().execute(
                "SELECT score, max_score FROM online_quiz_attempts WHERE quiz_id = ?",
                (quiz_id,),
            ).fetchone()
            answer = get_db().execute(
                "SELECT selected_option FROM online_quiz_answers WHERE question_id = ?",
                (question_id,),
            ).fetchone()
        self.assertEqual((attempt["score"], attempt["max_score"]), (2, 2))
        self.assertEqual(answer["selected_option"], "B")
        self.assertIn(b"Online test result", parent.get("/portal/notifications").data)
        parent_home = parent.get("/portal/")
        self.assertIn(b"Family notifications", parent_home.data)
        self.assertIn(b"Test results", parent_home.data)
        self.assertNotIn(b"Online tests", parent_home.data)
        with self.app.app_context():
            parent_notice_id = get_db().execute(
                """SELECT id FROM in_app_notifications
                   WHERE recipient_portal_account_id = (
                     SELECT id FROM portal_accounts WHERE username = 'asha.parent'
                   ) AND event_type = 'online_test_result'"""
            ).fetchone()["id"]
        read_response = self.post(
            f"/portal/notifications/{parent_notice_id}/read",
            client=parent, token_path="/portal/notifications",
        )
        self.assertEqual(read_response.status_code, 302)
        with self.app.app_context():
            self.assertIsNotNone(get_db().execute(
                "SELECT read_at FROM in_app_notifications WHERE id = ?",
                (parent_notice_id,),
            ).fetchone()["read_at"])
        staff_results = teacher.get(f"/study/online-tests/{quiz_id}")
        self.assertIn(b"Asha", staff_results.data)
        self.assertIn(b"2 / 2", staff_results.data)

        self.add_portal_account("chitra.student", "student", student_id=3)
        other_class_student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "chitra.student", "password": "password123"},
            client=other_class_student, token_path="/portal/student/login",
        )
        self.assertNotIn(b"Quick quiz", other_class_student.get("/portal/quizzes").data)
        self.assertEqual(other_class_student.get(f"/portal/quizzes/{quiz_id}").status_code, 404)

        self.assertEqual(parent.get("/portal/quizzes").status_code, 403)

    def test_online_test_draft_needs_a_question_and_is_not_visible_to_students(self):
        admin = self.app.test_client()
        self.post(
            "/login", {"username": "admin", "password": "password123"},
            client=admin, token_path="/login",
        )
        self.assertEqual(admin.get("/study/online-tests").status_code, 200)

        teacher = self.app.test_client()
        self.post("/login", {"username": "teacher", "password": "password123"},
                  client=teacher, token_path="/login")
        viewer = self.app.test_client()
        self.post("/login", {"username": "viewer", "password": "password123"},
                  client=viewer, token_path="/login")
        self.assertEqual(viewer.get("/study/online-tests").status_code, 403)
        created = self.post(
            "/study/online-tests/new",
            {"class_id": "1", "subject": "Science", "title": "Unpublished",
             "starts_at": (local_now(self.app.config["TIMEZONE"]) + timedelta(minutes=5))
                 .strftime("%Y-%m-%dT%H:%M")},
            client=teacher, token_path="/study/online-tests/new",
        )
        quiz_id = int(created.headers["Location"].rsplit("/", 1)[-1])
        response = self.post(
            f"/study/online-tests/{quiz_id}/publish",
            client=teacher, token_path=f"/study/online-tests/{quiz_id}",
        )
        self.assertEqual(response.status_code, 302)
        self.add_portal_account("asha.student", "student")
        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student, token_path="/portal/student/login",
        )
        self.assertNotIn(b"Unpublished", student.get("/portal/quizzes").data)
        self.assertEqual(student.get(f"/portal/quizzes/{quiz_id}").status_code, 404)
        with self.app.app_context():
            status = get_db().execute(
                "SELECT status FROM online_quizzes WHERE id = ?", (quiz_id,)
            ).fetchone()[0]
        self.assertEqual(status, "draft")

    def test_scheduled_quiz_blocks_early_start_and_notifies_parent_on_violation_and_miss(self):
        teacher = self.app.test_client()
        self.post("/login", {"username": "teacher", "password": "password123"},
                  client=teacher, token_path="/login")
        self.add_portal_account("asha.student", "student", student_id=1)
        self.add_portal_account("asha.parent", "parent", student_id=1)
        future_start = (local_now(self.app.config["TIMEZONE"]) + timedelta(minutes=5))
        created = self.post(
            "/study/online-tests/new",
            {"class_id": "1", "subject": "Science", "title": "Scheduled quiz",
             "starts_at": future_start.strftime("%Y-%m-%dT%H:%M"),
             "duration_minutes": "30"},
            client=teacher, token_path="/study/online-tests/new",
        )
        quiz_id = int(created.headers["Location"].rsplit("/", 1)[-1])
        self.post(
            f"/study/online-tests/{quiz_id}/questions",
            {"prompt": "Choose one.", "option_a": "A", "option_b": "B",
             "option_c": "C", "option_d": "D", "correct_option": "A"},
            client=teacher, token_path=f"/study/online-tests/{quiz_id}",
        )
        self.post(
            f"/study/online-tests/{quiz_id}/publish",
            client=teacher, token_path=f"/study/online-tests/{quiz_id}",
        )

        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student, token_path="/portal/student/login",
        )
        early_page = student.get(f"/portal/quizzes/{quiz_id}")
        self.assertIn(b"Not open yet", early_page.data)
        self.assertNotIn(b"Choose one.", early_page.data)
        early_start = self.post(
            f"/portal/quizzes/{quiz_id}",
            {"begin_test": "1", "fullscreen_confirmed": "1"},
            client=student, token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(early_start.status_code, 302)
        with self.app.app_context():
            self.assertEqual(
                get_db().execute(
                    "SELECT COUNT(*) FROM online_quiz_attempts WHERE quiz_id = ?",
                    (quiz_id,),
                ).fetchone()[0],
                0,
            )
            get_db().execute(
                "UPDATE online_quizzes SET starts_at = ? WHERE id = ?",
                ((local_now(self.app.config["TIMEZONE"]) - timedelta(minutes=1)).isoformat(),
                 quiz_id),
            )
            get_db().commit()
        self.post(
            f"/portal/quizzes/{quiz_id}",
            {"begin_test": "1", "fullscreen_confirmed": "1"},
            client=student, token_path=f"/portal/quizzes/{quiz_id}",
        )
        self.assertEqual(
            self.post(
                f"/portal/quizzes/{quiz_id}/violation",
                {"reason": "tab_hidden"}, client=student,
                token_path=f"/portal/quizzes/{quiz_id}",
            ).status_code,
            200,
        )
        with self.app.app_context():
            attempt = get_db().execute(
                "SELECT status, violation_count FROM online_quiz_attempts WHERE quiz_id = ?",
                (quiz_id,),
            ).fetchone()
        self.assertEqual((attempt["status"], attempt["violation_count"]), ("violation", 1))

        parent = self.app.test_client()
        self.post(
            "/portal/parent/login",
            {"username": "asha.parent", "password": "password123"},
            client=parent, token_path="/portal/parent/login",
        )
        self.assertIn(b"Online test result", parent.get("/portal/notifications").data)
        self.assertNotIn(b"Online test scheduled", parent.get("/portal/notifications").data)

        missed_start = local_now(self.app.config["TIMEZONE"]) + timedelta(minutes=5)
        missed = self.post(
            "/study/online-tests/new",
            {"class_id": "1", "subject": "Math", "title": "Missed quiz",
             "starts_at": missed_start.strftime("%Y-%m-%dT%H:%M"),
             "duration_minutes": "30"},
            client=teacher, token_path="/study/online-tests/new",
        )
        missed_id = int(missed.headers["Location"].rsplit("/", 1)[-1])
        self.post(
            f"/study/online-tests/{missed_id}/questions",
            {"prompt": "Choose one.", "option_a": "A", "option_b": "B",
             "option_c": "C", "option_d": "D", "correct_option": "A"},
            client=teacher, token_path=f"/study/online-tests/{missed_id}",
        )
        self.post(
            f"/study/online-tests/{missed_id}/publish",
            client=teacher, token_path=f"/study/online-tests/{missed_id}",
        )
        with self.app.app_context():
            get_db().execute(
                "UPDATE online_quizzes SET starts_at = ? WHERE id = ?",
                ((local_now(self.app.config["TIMEZONE"]) - timedelta(minutes=31)).isoformat(),
                 missed_id),
            )
            get_db().commit()
        parent.get("/portal/")
        missed_notice = parent.get("/portal/notifications")
        self.assertIn(b"Online test missed", missed_notice.data)
        with self.app.app_context():
            self.assertEqual(
                get_db().execute(
                    "SELECT status FROM online_quiz_attempts WHERE quiz_id = ? AND student_id = 1",
                    (missed_id,),
                ).fetchone()[0],
                "missed",
            )

    def test_portal_document_download_is_limited_to_linked_class(self):
        self.login_staff("teacher")
        self.post(
            "/study/materials",
            {
                "class_id": "2",
                "subject": "English",
                "title": "Poem",
                "file": (io.BytesIO(b"%PDF-1.7\nsample"), "poem.pdf"),
            },
            token_path="/study/materials",
            content_type="multipart/form-data",
        )
        self.add_portal_account("asha.student", "student", student_id=1)
        portal = self.app.test_client()
        self.post(
            "/portal/student/login", {"username": "asha.student", "password": "password123"},
            client=portal, token_path="/portal/student/login",
        )
        self.assertEqual(portal.get("/portal/download/1").status_code, 403)

    def test_video_lesson_progress_notes_handout_and_class_access(self):
        self.login_staff("teacher")
        with self.app.app_context():
            db = get_db()
            teacher_id = db.execute(
                "SELECT id FROM users WHERE username = 'teacher'"
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO class_timetable
                   (class_id, teacher_id, weekday, start_time, end_time, subject, created_at)
                   VALUES (1, ?, 0, '09:00', '10:00', 'Science', ?)""",
                (teacher_id, utcnow()),
            )
            db.commit()
        uploaded = self.post(
            "/study/videos",
            {
                "class_id": "1",
                "subject": "Science",
                "chapter": "Chapter 2 - Light",
                "title": "Reflection and mirrors",
                "duration_minutes": "1",
                "description": "A recorded chapter lesson.",
                "video": (io.BytesIO(b"\x00\x00\x00\x18ftypisom0000"), "light.mp4"),
                "pdf": (io.BytesIO(b"%PDF-1.7\nchapter notes"), "light-notes.pdf"),
            },
            token_path="/study/videos",
            content_type="multipart/form-data",
        )
        self.assertEqual(uploaded.status_code, 302)
        self.assertEqual(uploaded.headers["Location"], "/study/videos/1")
        self.assertEqual(self.client.get("/study/videos/1").status_code, 200)

        self.add_portal_account("asha.student", "student", student_id=1)
        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student,
            token_path="/portal/student/login",
        )
        home = student.get("/portal/")
        self.assertIn(b"My chapter lessons", home.data)
        self.assertIn(b"Your learning summary", home.data)
        lesson = student.get("/portal/videos/1")
        self.assertEqual(lesson.status_code, 200)
        self.assertIn(b"/static/app.js", lesson.data)
        video_response = student.get("/portal/videos/1/stream")
        self.assertEqual(video_response.headers["Content-Type"], "video/mp4")
        video_response.close()
        pdf_response = student.get("/portal/videos/1/pdf")
        self.assertEqual(pdf_response.status_code, 200)
        pdf_response.close()

        first = self.post(
            "/portal/videos/1/progress",
            {"position_seconds": "55", "played_seconds": "30"},
            client=student,
            token_path="/portal/videos/1",
        )
        second = self.post(
            "/portal/videos/1/progress",
            {"position_seconds": "58", "played_seconds": "25"},
            client=student,
            token_path="/portal/videos/1",
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.get_json(), {"progress_percent": 96.7, "completed": True})

        self.post(
            "/portal/videos/1",
            {"note": "Remember the angle of incidence."},
            client=student,
            token_path="/portal/videos/1",
        )
        with self.app.app_context():
            saved = get_db().execute(
                "SELECT watched_seconds, completed_at FROM video_progress WHERE video_id = 1"
            ).fetchone()
            note = get_db().execute(
                "SELECT note FROM video_notes WHERE video_id = 1 AND student_id = 1"
            ).fetchone()
        self.assertEqual(saved["watched_seconds"], 55)
        self.assertIsNotNone(saved["completed_at"])
        self.assertEqual(note["note"], "Remember the angle of incidence.")

        self.add_portal_account("ben.student", "student", student_id=2)
        other_student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "ben.student", "password": "password123"},
            client=other_student,
            token_path="/portal/student/login",
        )
        other_lesson = other_student.get("/portal/videos/1")
        self.assertEqual(other_lesson.status_code, 200)
        self.assertNotIn(b"Remember the angle of incidence.", other_lesson.data)
        self.assertEqual(other_student.get("/portal/videos/2").status_code, 404)

        report = self.client.get("/study/videos/1")
        self.assertIn(b"Asha", report.data)
        self.assertIn(b"Ben", report.data)
        self.assertIn(b"96.7%", report.data)
        self.add_portal_account("chitra.student", "student", student_id=3)
        different_class = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "chitra.student", "password": "password123"},
            client=different_class,
            token_path="/portal/student/login",
        )
        self.assertEqual(different_class.get("/portal/videos/1").status_code, 403)
        self.assertEqual(different_class.get("/portal/videos/1/stream").status_code, 403)

        staff_dashboard = self.client.get("/")
        self.assertIn(b"Class overview", staff_dashboard.data)
        self.assertIn(b"Chapter lessons", staff_dashboard.data)
        self.assertIn(b"96.7<span>%</span>", staff_dashboard.data)

    def test_whatsapp_invite_is_one_time_and_uses_approved_template(self):
        self.app.config["WHATSAPP_PROVIDER"] = "cloud_api"
        self.login_staff("admin")
        response = self.post(
            "/portal/manage/1/invite",
            {"account_type": "parent"},
            token_path="/portal/manage",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.provider.sent), 1)
        outgoing = self.provider.sent[0]
        self.assertEqual(outgoing.phone, "+919000000001")
        self.assertEqual(outgoing.template_name, "portal_invite")
        self.assertEqual(outgoing.template_params, (outgoing.text.rsplit(" ", 1)[-1],))
        token = re.search(r"/portal/accept/([A-Za-z0-9_-]+)", outgoing.text).group(1)

        setup = self.client.get(f"/portal/accept/{token}")
        self.assertEqual(setup.status_code, 200)
        self.assertEqual(setup.headers["Cache-Control"], "no-store")
        accepted = self.post(
            f"/portal/accept/{token}",
            {"username": "asha.parent", "password": "parentpass123",
             "confirm_password": "parentpass123"},
            token_path=f"/portal/accept/{token}",
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(self.client.get(f"/portal/accept/{token}").status_code, 404)
        with self.app.app_context():
            row = get_db().execute(
                "SELECT account_type, student_id FROM portal_accounts WHERE username='asha.parent'"
            ).fetchone()
        self.assertEqual((row["account_type"], row["student_id"]), ("parent", 1))

    def test_invites_are_not_logged_or_sent_by_console_provider(self):
        self.login_staff("admin")
        response = self.post(
            "/portal/manage/1/invite", {"account_type": "student"}, token_path="/portal/manage"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.provider.sent, [])
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM portal_invites").fetchone()[0], 0)

    def test_student_and_parent_have_separate_signin_links_and_account_types(self):
        self.add_portal_account("asha.student", "student")
        self.add_portal_account("asha.parent", "parent")
        old_login = self.client.get("/portal/login")
        self.assertEqual(old_login.status_code, 302)
        self.assertEqual(old_login.headers["Location"], "/portal/student/login")

        wrong_portal = self.app.test_client()
        wrong = self.post(
            "/portal/student/login",
            {"username": "asha.parent", "password": "password123"},
            client=wrong_portal,
            token_path="/portal/student/login",
        )
        self.assertEqual(wrong.status_code, 200)
        self.assertIn(b"Invalid username or password.", wrong.data)

        parent_portal = self.app.test_client()
        parent = self.post(
            "/portal/parent/login",
            {"username": "asha.parent", "password": "password123"},
            client=parent_portal,
            token_path="/portal/parent/login",
        )
        self.assertEqual(parent.status_code, 302)
        self.assertEqual(parent.headers["Location"], "/portal/")
        self.assertIn(b"Parent Portal", parent_portal.get("/portal/").data)
        signed_out = self.post(
            "/portal/logout", client=parent_portal, token_path="/portal/"
        )
        self.assertEqual(signed_out.headers["Location"], "/portal/parent/login")

    def test_student_welcome_uses_photo_when_available_and_initial_otherwise(self):
        self.add_portal_account("asha.student", "student")
        student = self.app.test_client()
        self.post(
            "/portal/student/login",
            {"username": "asha.student", "password": "password123"},
            client=student,
            token_path="/portal/student/login",
        )

        page = student.get("/portal/").get_data(as_text=True)
        self.assertIn(
            '<span class="student-hero-avatar student-hero-initial" aria-hidden="true">A</span>',
            page,
        )
        self.assertNotIn('class="student-hero-avatar" src=', page)

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII="
        )
        with self.app.app_context():
            photo_key = save_profile_photo(
                FileStorage(stream=io.BytesIO(png), filename="student.png")
            )
            db = get_db()
            db.execute("UPDATE students SET photo_key = ? WHERE id = 1", (photo_key,))
            db.commit()

        page = student.get("/portal/").get_data(as_text=True)
        self.assertRegex(
            page,
            r'<img class="student-hero-avatar" src="/portal/student-photo"\s+'
            r'alt="Photo of Asha">',
        )
        self.assertNotIn("student-hero-initial", page)
        photo = student.get("/portal/student-photo")
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.mimetype, "image/png")
        photo.close()


if __name__ == "__main__":
    unittest.main()
