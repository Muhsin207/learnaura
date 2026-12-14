import io
import math
import re
import sqlite3
import uuid
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.utils import secure_filename

from ..db import get_db
from ..notifications.in_app import notify_class, notify_student_accounts
from ..security import permission_required
from ..utils import local_now, utcnow
from . import bp
from .files import send_document, video_storage_path
from .online_quizzes import parse_quiz_start

_FILE_TYPES = {
    ".pdf": ("application/pdf", lambda data: data.startswith(b"%PDF-")),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        lambda data: _valid_docx(data),
    ),
    ".jpg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".png": ("image/png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
}
_TEST_NUMBER_RE = re.compile(r"^\d+(?:\.\d{1,2})?$")


def _valid_docx(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
        return "[Content_Types].xml" in names and "word/document.xml" in names
    except zipfile.BadZipFile:
        return False


def _classes():
    return get_db().execute("SELECT id, name FROM classes ORDER BY name").fetchall()


@bp.route("/materials", methods=("GET", "POST"))
@permission_required("study.manage")
def documents():
    db = get_db()
    classes = _classes()
    if request.method == "POST":
        class_id = request.form.get("class_id", "")
        subject = request.form.get("subject", "").strip()
        title = request.form.get("title", "").strip()
        upload = request.files.get("file")
        errors = []
        if not class_id.isdigit() or db.execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
            errors.append("Choose a valid class.")
        if not subject or len(subject) > 80:
            errors.append("Subject is required (max 80 characters).")
        if not title or len(title) > 120:
            errors.append("Document title is required (max 120 characters).")
        if upload is None or not upload.filename:
            errors.append("Choose a document to upload.")

        payload = b""
        original_filename = ""
        content_type = ""
        extension = ""
        if upload is not None and upload.filename:
            original_filename = secure_filename(upload.filename)
            extension = Path(original_filename).suffix.lower()
            spec = _FILE_TYPES.get(extension)
            if not original_filename or spec is None:
                errors.append("Allowed file types: PDF, DOCX, JPG, JPEG, and PNG.")
            else:
                payload = upload.stream.read(current_app.config["STUDY_DOCUMENT_MAX_BYTES"] + 1)
                if len(payload) > current_app.config["STUDY_DOCUMENT_MAX_BYTES"]:
                    errors.append("Document exceeds the 10 MB limit.")
                elif not spec[1](payload):
                    errors.append("The uploaded file content does not match its file type.")
                content_type = spec[0]

        if not errors:
            storage_key = f"{uuid.uuid4().hex}{extension}"
            directory = Path(current_app.config["DATABASE"]).parent / "study_documents"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / storage_key
            path.write_bytes(payload)
            try:
                document_id = db.execute(
                    """INSERT INTO study_documents
                       (class_id, subject, title, original_filename, storage_key, content_type,
                        file_size, uploaded_by, uploaded_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (int(class_id), subject, title, original_filename, storage_key,
                     content_type, len(payload), g.user["id"], utcnow()),
                ).lastrowid
                notify_class(
                    db, int(class_id), event_type="study_material",
                    event_key=f"study-material:{document_id}",
                    title="New study material",
                    body=f"{title} for {subject} is now available in your class portal.",
                    link="/portal/", include_students=True, created_by=g.user["id"],
                )
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                path.unlink(missing_ok=True)
                errors.append("Could not save this document. Please try again.")
            except Exception:
                db.rollback()
                path.unlink(missing_ok=True)
                raise
            else:
                flash("Study document uploaded.", "success")
                return redirect(url_for("study.documents"))
        for error in errors:
            flash(error, "error")

    documents = db.execute(
        """SELECT d.*, c.name AS class_name FROM study_documents d
           JOIN classes c ON c.id = d.class_id ORDER BY d.uploaded_at DESC, d.id DESC"""
    ).fetchall()
    return render_template("study/documents.html", classes=classes, documents=documents)


@bp.route("/documents/<int:document_id>/download")
@permission_required("study.manage")
def download_staff_document(document_id):
    document = get_db().execute(
        "SELECT * FROM study_documents WHERE id = ?", (document_id,)
    ).fetchone()
    if document is None:
        abort(404)
    return send_document(document)


def _store_video(upload):
    filename = secure_filename(upload.filename or "")
    extension = Path(filename).suffix.lower()
    content_types = {".mp4": "video/mp4", ".webm": "video/webm"}
    if not filename or extension not in content_types:
        return None, "Choose an MP4 or WebM video."

    header = upload.stream.read(16)
    valid_header = (
        extension == ".mp4" and len(header) >= 8 and header[4:8] == b"ftyp"
    ) or (extension == ".webm" and header.startswith(b"\x1aE\xdf\xa3"))
    if not valid_header:
        return None, "The video contents do not match an MP4 or WebM file."

    directory = Path(current_app.config["DATABASE"]).parent / "study_videos"
    directory.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid.uuid4().hex}{extension}"
    path = directory / storage_key
    maximum = current_app.config["STUDY_VIDEO_MAX_BYTES"]
    size = len(header)
    if size > maximum:
        return None, "Video exceeds the configured upload limit."
    too_large = False
    try:
        with path.open("wb") as target:
            target.write(header)
            while True:
                chunk = upload.stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > maximum:
                    too_large = True
                    break
                target.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if too_large:
        path.unlink(missing_ok=True)
        return None, "Video exceeds the configured upload limit."
    return {
        "filename": filename,
        "storage_key": storage_key,
        "content_type": content_types[extension],
        "file_size": size,
    }, None


def _store_lesson_pdf(upload):
    if upload is None or not upload.filename:
        return None, None
    filename = secure_filename(upload.filename)
    if not filename or Path(filename).suffix.lower() != ".pdf":
        return None, "The lesson handout must be a PDF."
    payload = upload.stream.read(current_app.config["STUDY_DOCUMENT_MAX_BYTES"] + 1)
    if len(payload) > current_app.config["STUDY_DOCUMENT_MAX_BYTES"]:
        return None, "The lesson PDF exceeds the 10 MB limit."
    if not payload.startswith(b"%PDF-"):
        return None, "The lesson PDF contents do not match its file type."
    directory = Path(current_app.config["DATABASE"]).parent / "study_videos"
    directory.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid.uuid4().hex}.pdf"
    (directory / storage_key).write_bytes(payload)
    return {"filename": filename, "storage_key": storage_key}, None


@bp.route("/videos", methods=("GET", "POST"))
@permission_required("study.manage")
def videos():
    db = get_db()
    classes = _classes()
    if request.method == "POST":
        class_id = request.form.get("class_id", "")
        subject = request.form.get("subject", "").strip()
        chapter = request.form.get("chapter", "").strip()
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        duration_raw = request.form.get("duration_minutes", "").strip()
        errors = []
        if not class_id.isdigit() or db.execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
            errors.append("Choose a valid class.")
        if not subject or len(subject) > 80:
            errors.append("Subject is required (max 80 characters).")
        if not chapter or len(chapter) > 120:
            errors.append("Chapter is required (max 120 characters).")
        if not title or len(title) > 160:
            errors.append("Lesson title is required (max 160 characters).")
        if len(description) > 2000:
            errors.append("Description must be at most 2000 characters.")
        try:
            duration_minutes = int(duration_raw)
            if not 1 <= duration_minutes <= 180:
                raise ValueError
        except ValueError:
            duration_minutes = None
            errors.append("Enter a lesson length from 1 to 180 minutes.")

        video_upload = request.files.get("video")
        if video_upload is None or not video_upload.filename:
            errors.append("Choose an MP4 or WebM video to upload.")
        video_file = None
        pdf_file = None
        if not errors:
            video_file, video_error = _store_video(video_upload)
            if video_error:
                errors.append(video_error)
        pdf_upload = request.files.get("pdf")
        if not errors:
            pdf_file, pdf_error = _store_lesson_pdf(pdf_upload)
            if pdf_error:
                errors.append(pdf_error)

        if not errors:
            try:
                lesson_id = db.execute(
                    """INSERT INTO video_lessons
                       (class_id, subject, chapter, title, description, duration_minutes,
                        video_filename, video_storage_key, video_content_type, video_file_size,
                        pdf_filename, pdf_storage_key, uploaded_by, uploaded_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (int(class_id), subject, chapter, title, description, duration_minutes,
                     video_file["filename"], video_file["storage_key"], video_file["content_type"],
                     video_file["file_size"], pdf_file["filename"] if pdf_file else None,
                     pdf_file["storage_key"] if pdf_file else None, g.user["id"], utcnow()),
                ).lastrowid
                notify_class(
                    db, int(class_id), event_type="video_lesson",
                    event_key=f"video-lesson:{lesson_id}",
                    title="New video lesson",
                    body=f"{title} for {chapter} is now available in your class portal.",
                    link="/portal/", include_students=True, created_by=g.user["id"],
                )
                db.commit()
            except Exception:
                db.rollback()
                video_storage_path(video_file["storage_key"]).unlink(missing_ok=True)
                if pdf_file:
                    video_storage_path(pdf_file["storage_key"]).unlink(missing_ok=True)
                raise
            flash("Chapter video lesson published to the linked student portal.", "success")
            return redirect(url_for("study.video_report", lesson_id=lesson_id))
        if video_file:
            video_storage_path(video_file["storage_key"]).unlink(missing_ok=True)
        if pdf_file:
            video_storage_path(pdf_file["storage_key"]).unlink(missing_ok=True)
        for error in errors:
            flash(error, "error")

    lessons = db.execute(
        """SELECT v.*, c.name AS class_name,
                  COUNT(DISTINCT CASE WHEN p.watched_seconds > 0 THEN p.student_id END) AS students_watched,
                  ROUND(AVG(CASE WHEN p.student_id IS NULL THEN 0
                    ELSE MIN(100.0, p.furthest_seconds * 100.0 / (v.duration_minutes * 60))
                  END), 1) AS average_progress
           FROM video_lessons v JOIN classes c ON c.id = v.class_id
           LEFT JOIN students s ON s.class_id = v.class_id AND s.is_active = 1
           LEFT JOIN video_progress p ON p.video_id = v.id AND p.student_id = s.id
           GROUP BY v.id ORDER BY v.uploaded_at DESC, v.id DESC"""
    ).fetchall()
    return render_template("study/videos.html", classes=classes, lessons=lessons)


@bp.route("/videos/<int:lesson_id>")
@permission_required("study.manage")
def video_report(lesson_id):
    db = get_db()
    lesson = db.execute(
        """SELECT v.*, c.name AS class_name FROM video_lessons v
           JOIN classes c ON c.id = v.class_id WHERE v.id = ?""",
        (lesson_id,),
    ).fetchone()
    if lesson is None:
        abort(404)
    students = db.execute(
        """SELECT s.id, s.name, s.roll_no, p.position_seconds, p.furthest_seconds,
                  p.watched_seconds, p.updated_at, p.completed_at,
                  CASE WHEN p.student_id IS NULL THEN 0
                    ELSE MIN(100.0, ROUND(p.furthest_seconds * 100.0 /
                                          (v.duration_minutes * 60), 1))
                  END AS progress_percent
           FROM students s CROSS JOIN video_lessons v
           LEFT JOIN video_progress p ON p.video_id = v.id AND p.student_id = s.id
           WHERE v.id = ? AND s.class_id = v.class_id AND s.is_active = 1
           ORDER BY LENGTH(s.roll_no), s.roll_no""",
        (lesson_id,),
    ).fetchall()
    watched = sum(1 for student in students if student["watched_seconds"] and
                  student["watched_seconds"] > 0)
    completed = sum(1 for student in students if student["completed_at"])
    average_progress = round(
        sum(student["progress_percent"] for student in students) / len(students), 1
    ) if students else 0
    return render_template(
        "study/video_report.html", lesson=lesson, students=students, watched=watched,
        completed=completed, average_progress=average_progress,
    )


@bp.route("/videos/<int:lesson_id>/stream")
@permission_required("study.manage")
def stream_staff_video(lesson_id):
    lesson = get_db().execute(
        "SELECT * FROM video_lessons WHERE id = ?", (lesson_id,)
    ).fetchone()
    if lesson is None:
        abort(404)
    path = video_storage_path(lesson["video_storage_key"])
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype=lesson["video_content_type"], conditional=True,
                     download_name=lesson["video_filename"])


@bp.route("/videos/<int:lesson_id>/pdf")
@permission_required("study.manage")
def download_lesson_pdf(lesson_id):
    lesson = get_db().execute(
        "SELECT pdf_filename, pdf_storage_key FROM video_lessons WHERE id = ?", (lesson_id,)
    ).fetchone()
    if lesson is None:
        abort(404)
    if not lesson["pdf_storage_key"]:
        abort(404)
    path = video_storage_path(lesson["pdf_storage_key"])
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype="application/pdf", as_attachment=True,
                     download_name=lesson["pdf_filename"])


@bp.route("/online-tests")
@permission_required("marks.manage")
def online_tests():
    rows = get_db().execute(
        """SELECT q.*, c.name AS class_name,
                  COUNT(DISTINCT question.id) AS question_count,
                  COUNT(DISTINCT attempt.id) AS attempt_count
           FROM online_quizzes q
           JOIN classes c ON c.id = q.class_id
           LEFT JOIN online_quiz_questions question ON question.quiz_id = q.id
           LEFT JOIN online_quiz_attempts attempt ON attempt.quiz_id = q.id
           GROUP BY q.id ORDER BY q.created_at DESC, q.id DESC"""
    ).fetchall()
    return render_template("study/online_tests.html", quizzes=rows)


@bp.route("/online-tests/new", methods=("GET", "POST"))
@permission_required("marks.manage")
def new_online_test():
    classes = _classes()
    if request.method == "POST":
        class_id = request.form.get("class_id", "")
        subject = request.form.get("subject", "").strip()
        title = request.form.get("title", "").strip()
        instructions = request.form.get("instructions", "").strip()
        start_raw = request.form.get("starts_at", "").strip()
        duration_raw = request.form.get("duration_minutes", "30").strip()
        errors = []
        if not class_id.isdigit() or get_db().execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
            errors.append("Choose a valid class.")
        if not subject or len(subject) > 80:
            errors.append("Subject is required (max 80 characters).")
        if not title or len(title) > 120:
            errors.append("Quiz title is required (max 120 characters).")
        if len(instructions) > 1000:
            errors.append("Instructions must be at most 1000 characters.")
        start = None
        try:
            start = parse_quiz_start(start_raw, current_app.config["TIMEZONE"])
            if start <= local_now(current_app.config["TIMEZONE"]):
                errors.append("The scheduled start time must be in the future.")
        except (TypeError, ValueError):
            errors.append("Choose a valid scheduled start time.")
        if (not duration_raw.isdigit() or len(duration_raw) > 3
                or not 1 <= int(duration_raw) <= 180):
            errors.append("Test duration must be from 1 to 180 minutes.")
        if not errors:
            db = get_db()
            try:
                quiz_id = db.execute(
                    """INSERT INTO online_quizzes
                       (class_id, subject, title, instructions, starts_at, duration_minutes,
                        security_enabled, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                    (int(class_id), subject, title, instructions,
                     start.isoformat(timespec="seconds"), int(duration_raw),
                     g.user["id"], utcnow()),
                ).lastrowid
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                errors.append("Could not create this online test.")
            else:
                flash("Online test created as a draft. Add questions before publishing.", "success")
                return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))
        for error in errors:
            flash(error, "error")
    return render_template("study/online_test_new.html", classes=classes)


def _online_test_or_404(db, quiz_id):
    quiz = db.execute(
        """SELECT q.*, c.name AS class_name FROM online_quizzes q
           JOIN classes c ON c.id = q.class_id WHERE q.id = ?""",
        (quiz_id,),
    ).fetchone()
    if quiz is None:
        abort(404)
    return quiz


@bp.route("/online-tests/<int:quiz_id>")
@permission_required("marks.manage")
def edit_online_test(quiz_id):
    db = get_db()
    quiz = _online_test_or_404(db, quiz_id)
    questions = db.execute(
        """SELECT * FROM online_quiz_questions WHERE quiz_id = ?
           ORDER BY position, id""",
        (quiz_id,),
    ).fetchall()
    attempts = db.execute(
        """SELECT a.score, a.max_score, a.submitted_at, a.status, s.name, s.roll_no
           FROM online_quiz_attempts a JOIN students s ON s.id = a.student_id
           WHERE a.quiz_id = ? ORDER BY a.submitted_at DESC, s.name""",
        (quiz_id,),
    ).fetchall()
    return render_template(
        "study/online_test_edit.html", quiz=quiz, questions=questions, attempts=attempts
    )


@bp.route("/online-tests/<int:quiz_id>/questions", methods=("POST",))
@permission_required("marks.manage")
def add_online_test_question(quiz_id):
    db = get_db()
    quiz = _online_test_or_404(db, quiz_id)
    if quiz["status"] != "draft":
        flash("Published online tests can no longer be changed.", "error")
        return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))

    prompt = request.form.get("prompt", "").strip()
    options = {
        key: request.form.get(f"option_{key.lower()}", "").strip()
        for key in ("A", "B", "C", "D")
    }
    correct_option = request.form.get("correct_option", "").strip().upper()
    points_raw = request.form.get("points", "1").strip()
    errors = []
    if not prompt or len(prompt) > 1000:
        errors.append("Question is required (max 1000 characters).")
    for key, option in options.items():
        if not option or len(option) > 300:
            errors.append(f"Option {key} is required (max 300 characters).")
    if correct_option not in options:
        errors.append("Choose the correct option.")
    if (not points_raw.isdigit() or len(points_raw) > 3
            or not 1 <= int(points_raw) <= 100):
        errors.append("Points must be a whole number from 1 to 100.")
    if errors:
        for error in errors:
            flash(error, "error")
        return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))

    try:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT status FROM online_quizzes WHERE id = ?", (quiz_id,)
        ).fetchone()
        if current is None:
            db.rollback()
            abort(404)
        if current["status"] != "draft":
            db.rollback()
            flash("Published online tests can no longer be changed.", "error")
            return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))
        position = db.execute(
            "SELECT COALESCE(MAX(position), 0) + 1 FROM online_quiz_questions WHERE quiz_id = ?",
            (quiz_id,),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO online_quiz_questions
               (quiz_id, position, prompt, option_a, option_b, option_c, option_d,
                correct_option, points)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (quiz_id, position, prompt, options["A"], options["B"], options["C"],
             options["D"], correct_option, int(points_raw)),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash("Question added.", "success")
    return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))


@bp.route("/online-tests/<int:quiz_id>/publish", methods=("POST",))
@permission_required("marks.manage")
def publish_online_test(quiz_id):
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        quiz = db.execute(
            """SELECT status, class_id, title, starts_at, duration_minutes
               FROM online_quizzes WHERE id = ?""",
            (quiz_id,),
        ).fetchone()
        if quiz is None:
            db.rollback()
            abort(404)
        if quiz["status"] != "draft":
            db.rollback()
            flash("This online test is already published.", "error")
            return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))
        count = db.execute(
            "SELECT COUNT(*) FROM online_quiz_questions WHERE quiz_id = ?", (quiz_id,)
        ).fetchone()[0]
        if count == 0:
            db.rollback()
            flash("Add at least one question before publishing.", "error")
            return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))
        db.execute(
            """UPDATE online_quizzes SET status = 'published', published_at = ?
               WHERE id = ? AND status = 'draft'""",
            (utcnow(), quiz_id),
        )
        notify_class(
            db, quiz["class_id"], event_type="online_test_scheduled",
            event_key=f"online-test:{quiz_id}:scheduled",
            title="Online test scheduled",
            body=f"{quiz['title']} is scheduled for {quiz['starts_at']} "
                 f"({quiz['duration_minutes']} minutes).",
            link=url_for("portal.quizzes"), include_students=True,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash("Online test published to students in its class.", "success")
    return redirect(url_for("study.edit_online_test", quiz_id=quiz_id))


@bp.route("/tests")
@permission_required("marks.manage")
def tests():
    rows = get_db().execute(
        """SELECT t.*, c.name AS class_name FROM class_tests t
           JOIN classes c ON c.id = t.class_id
           ORDER BY t.test_date DESC, t.id DESC"""
    ).fetchall()
    return render_template("study/tests.html", tests=rows)


@bp.route("/tests/new", methods=("GET", "POST"))
@permission_required("marks.manage")
def new_test():
    classes = _classes()
    if request.method == "POST":
        class_id = request.form.get("class_id", "")
        subject = request.form.get("subject", "").strip()
        title = request.form.get("title", "").strip()
        test_date = request.form.get("test_date", "").strip()
        max_raw = request.form.get("max_marks", "").strip()
        errors = []
        if not class_id.isdigit() or get_db().execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
            errors.append("Choose a valid class.")
        if not subject or len(subject) > 80:
            errors.append("Subject is required (max 80 characters).")
        if not title or len(title) > 120:
            errors.append("Test name is required (max 120 characters).")
        try:
            parsed_date = date.fromisoformat(test_date)
        except ValueError:
            parsed_date = None
            errors.append("Enter a valid test date.")
        try:
            max_marks = Decimal(max_raw)
            if not max_marks.is_finite() or max_marks <= 0 or max_marks > 10000:
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            max_marks = None
            errors.append("Maximum marks must be greater than 0 and no more than 10000.")
        if not errors:
            db = get_db()
            try:
                test_id = db.execute(
                    """INSERT INTO class_tests
                       (class_id, subject, title, test_date, max_marks, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (int(class_id), subject, title, parsed_date.isoformat(), float(max_marks),
                     g.user["id"], utcnow()),
                ).lastrowid
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                errors.append("Could not create this test.")
            else:
                flash("Class test created as a draft.", "success")
                return redirect(url_for("study.edit_test", test_id=test_id))
        for error in errors:
            flash(error, "error")
    return render_template("study/test_new.html", classes=classes)


@bp.route("/tests/<int:test_id>")
@permission_required("marks.manage")
def edit_test(test_id):
    db = get_db()
    test = db.execute(
        """SELECT t.*, c.name AS class_name FROM class_tests t
           JOIN classes c ON c.id = t.class_id WHERE t.id = ?""",
        (test_id,),
    ).fetchone()
    if test is None:
        abort(404)
    students = db.execute(
        """SELECT s.id, s.roll_no, s.name, m.marks FROM students s
           LEFT JOIN test_marks m ON m.student_id = s.id AND m.test_id = ?
           WHERE s.class_id = ? AND s.is_active = 1
           ORDER BY LENGTH(s.roll_no), s.roll_no""",
        (test_id, test["class_id"]),
    ).fetchall()
    return render_template("study/test_marks.html", test=test, students=students)


@bp.route("/tests/<int:test_id>/marks", methods=("POST",))
@permission_required("marks.manage")
def save_marks(test_id):
    db = get_db()
    test = db.execute("SELECT * FROM class_tests WHERE id = ?", (test_id,)).fetchone()
    if test is None:
        abort(404)
    if test["status"] != "draft":
        flash("Published marks are locked.", "error")
        return redirect(url_for("study.edit_test", test_id=test_id))

    students = db.execute(
        "SELECT id FROM students WHERE class_id = ? AND is_active = 1",
        (test["class_id"],),
    ).fetchall()
    allowed = {row["id"] for row in students}
    updates = []
    errors = []
    max_marks = Decimal(str(test["max_marks"]))
    for key in request.form:
        if not key.startswith("mark_"):
            continue
        student_text = key[5:]
        if not student_text.isdigit() or int(student_text) not in allowed:
            errors.append("A submitted student does not belong to this class.")
            break
        raw = request.form.get(key, "").strip()
        if not raw:
            continue
        if not _TEST_NUMBER_RE.fullmatch(raw):
            errors.append("Marks must be a number with at most two decimal places.")
            break
        try:
            score = Decimal(raw)
        except InvalidOperation:
            errors.append("Marks must be a valid number.")
            break
        if score < 0 or score > max_marks:
            errors.append(f"Marks must be between 0 and {test['max_marks']:g}.")
            break
        updates.append((float(score), int(student_text)))
    if errors:
        for error in errors:
            flash(error, "error")
        return redirect(url_for("study.edit_test", test_id=test_id))

    now = utcnow()
    try:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT status FROM class_tests WHERE id = ?", (test_id,)).fetchone()
        if current is None or current["status"] != "draft":
            db.rollback()
            flash("Published marks are locked.", "error")
            return redirect(url_for("study.edit_test", test_id=test_id))
        for score, student_id in updates:
            db.execute(
                """INSERT INTO test_marks (test_id, student_id, marks, updated_by, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (test_id, student_id) DO UPDATE SET
                       marks = excluded.marks, updated_by = excluded.updated_by,
                       updated_at = excluded.updated_at""",
                (test_id, student_id, score, g.user["id"], now),
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash(f"Saved marks for {len(updates)} student(s).", "success")
    return redirect(url_for("study.edit_test", test_id=test_id))


@bp.route("/tests/<int:test_id>/publish", methods=("POST",))
@permission_required("marks.manage")
def publish_test(test_id):
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        test = db.execute("SELECT * FROM class_tests WHERE id = ?", (test_id,)).fetchone()
        if test is None:
            db.rollback()
            abort(404)
        if test["status"] != "draft":
            db.rollback()
            flash("This test is already published.", "error")
            return redirect(url_for("study.edit_test", test_id=test_id))
        expected = db.execute(
            "SELECT COUNT(*) FROM students WHERE class_id = ? AND is_active = 1",
            (test["class_id"],),
        ).fetchone()[0]
        marked = db.execute(
            """SELECT COUNT(*) FROM test_marks m JOIN students s ON s.id = m.student_id
               WHERE m.test_id = ? AND s.is_active = 1 AND s.class_id = ?""",
            (test_id, test["class_id"]),
        ).fetchone()[0]
        if expected == 0 or marked != expected:
            db.rollback()
            flash("Enter marks for every active student before publishing.", "error")
            return redirect(url_for("study.edit_test", test_id=test_id))
        changed = db.execute(
            """UPDATE class_tests SET status = 'published', published_at = ?
               WHERE id = ? AND status = 'draft'""",
            (utcnow(), test_id),
        ).rowcount
        if not changed:
            db.rollback()
            flash("This test was already published.", "error")
            return redirect(url_for("study.edit_test", test_id=test_id))
        results = db.execute(
            """SELECT m.student_id, s.name, m.marks FROM test_marks m
               JOIN students s ON s.id = m.student_id
               WHERE m.test_id = ? AND s.is_active = 1 AND s.class_id = ?""",
            (test_id, test["class_id"]),
        ).fetchall()
        for result in results:
            notify_student_accounts(
                db, result["student_id"], event_type="class_test_result",
                event_key=f"class-test-result:{test_id}:student:{result['student_id']}",
                title="Class test result published",
                body=f"{test['title']}: {result['marks']:g} out of {test['max_marks']:g}.",
                link="/portal/", include_student=True, include_parent=True,
                created_by=g.user["id"],
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash("Marks published to the linked student and parent accounts.", "success")
    return redirect(url_for("study.edit_test", test_id=test_id))
