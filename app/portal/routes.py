import hashlib
import math
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from flask import abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash

from ..captcha import issue_challenge, verify_challenge
from ..db import get_db
from ..security import MAX_FAILED_LOGINS, hash_password, permission_required
from ..notifications.in_app import (
    list_notifications, mark_notification_read as mark_in_app_notification_read,
    notify_online_test_result, recent_notifications, unread_count,
)
from ..study.files import video_storage_path
from ..utils import is_valid_e164, local_now, to_int, utc_in, utcnow
from ..notifications.whatsapp import Outgoing
from ..profile_media import send_profile_photo
from ..study.online_quizzes import (
    close_attempt, parse_quiz_start, quiz_window, reconcile_expired_quizzes,
)
from . import bp
from .security import load_portal_account, portal_required

_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
_DUMMY_HASH = hash_password("not-a-real-portal-password")
_INVITE_TYPES = ("student", "parent")


@bp.route("/login")
def login():
    if load_portal_account() is not None:
        return redirect(url_for("portal.home"))
    session.pop("portal_account_id", None)
    return redirect(url_for("portal.student_login"))


@bp.route("/student/login", methods=("GET", "POST"))
def student_login():
    return _login_for_type("student")


@bp.route("/parent/login", methods=("GET", "POST"))
def parent_login():
    return _login_for_type("parent")


def _login_for_type(account_type):
    current_account = load_portal_account()
    if current_account is not None and current_account["account_type"] == account_type:
        return redirect(url_for("portal.home"))

    if request.method == "POST":
        if not verify_challenge(request.form.get("captcha_token"), request.form.get("captcha_answer")):
            flash("Solve the security question and try again.", "error")
        else:
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            db = get_db()
            account = db.execute(
                """SELECT a.* FROM portal_accounts a
                   JOIN students s ON s.id = a.student_id
                   WHERE a.username = ? AND a.account_type = ?
                     AND a.is_active = 1 AND s.is_active = 1""",
                (username, account_type),
            ).fetchone()
            if account is None:
                check_password_hash(_DUMMY_HASH, password)
            else:
                password_ok = check_password_hash(account["password_hash"], password)
                locked = bool(account["locked_until"]) and account["locked_until"] > utcnow()
                if password_ok and not locked:
                    db.execute(
                        "UPDATE portal_accounts SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
                        (account["id"],),
                    )
                    db.commit()
                    session.clear()
                    session["portal_account_id"] = account["id"]
                    session["_login_transition"] = True
                    session.permanent = True
                    return redirect(url_for("portal.home"))
                if not locked:
                    db.execute(
                        """UPDATE portal_accounts
                           SET failed_attempts = failed_attempts + 1,
                               locked_until = CASE WHEN failed_attempts + 1 >= ? THEN ? ELSE locked_until END
                           WHERE id = ?""",
                        (MAX_FAILED_LOGINS, utc_in(15), account["id"]),
                    )
                    db.commit()
            flash("Invalid username or password.", "error")
    return render_template(
        "portal/signin.html", account_type=account_type, captcha=issue_challenge()
    )


@bp.route("/logout", methods=("POST",))
@portal_required
def logout():
    endpoint = "portal.student_login" if g.portal_account["account_type"] == "student" else "portal.parent_login"
    session.clear()
    flash("You have signed out.", "success")
    return redirect(url_for(endpoint))


@bp.route("/")
@portal_required
def home():
    db = get_db()
    account = g.portal_account
    reconcile_expired_quizzes(db, current_app.config["TIMEZONE"])
    db.commit()
    documents = db.execute(
        """SELECT id, subject, title, original_filename, uploaded_at
           FROM study_documents WHERE class_id = ? ORDER BY subject, title""",
        (account["class_id"],),
    ).fetchall()
    videos = db.execute(
        """SELECT v.id, v.subject, v.chapter, v.title, v.description, v.duration_minutes,
                  v.pdf_filename, p.watched_seconds, p.furthest_seconds, p.updated_at,
                  p.completed_at,
                  CASE WHEN p.student_id IS NULL THEN 0
                    ELSE MIN(100.0, ROUND(p.furthest_seconds * 100.0 /
                                          (v.duration_minutes * 60), 1))
                  END AS progress_percent
           FROM video_lessons v
           LEFT JOIN video_progress p ON p.video_id = v.id AND p.student_id = ?
           WHERE v.class_id = ? ORDER BY v.subject, v.chapter, v.title""",
        (account["student_id"], account["class_id"]),
    ).fetchall()
    marks = db.execute(
        """SELECT t.id, t.subject, t.title, t.test_date, t.max_marks, m.marks
           FROM class_tests t
           JOIN test_marks m ON m.test_id = t.id AND m.student_id = ?
           WHERE t.class_id = ? AND t.status = 'published'
           ORDER BY t.test_date DESC, t.id DESC""",
        (account["student_id"], account["class_id"]),
    ).fetchall()
    attendance = db.execute(
        """SELECT COUNT(r.id) AS total_marks,
                  COALESCE(SUM(CASE WHEN r.status IN ('present', 'late') THEN 1 ELSE 0 END), 0)
                    AS attended
           FROM attendance_sessions a
           LEFT JOIN attendance_records r ON r.session_id = a.id AND r.student_id = ?
           WHERE a.class_id = ? AND a.status = 'finalized'""",
        (account["student_id"], account["class_id"]),
    ).fetchone()
    attendance_percent = round(
        attendance["attended"] * 100 / attendance["total_marks"], 1
    ) if attendance["total_marks"] else None
    completed_lessons = sum(1 for video in videos if video["completed_at"])
    average_progress = round(
        sum(video["progress_percent"] for video in videos) / len(videos), 1
    ) if videos else 0
    average_marks = round(
        sum(test["marks"] * 100 / test["max_marks"] for test in marks) / len(marks), 1
    ) if marks else None
    student_stats = {
        "attendance_percent": attendance_percent,
        "attendance_sessions": attendance["total_marks"],
        "completed_lessons": completed_lessons,
        "lesson_count": len(videos),
        "average_progress": average_progress,
        "average_marks": average_marks,
        "published_tests": len(marks),
    }
    portal_notifications = recent_notifications(
        db, portal_account_id=account["id"],
        portal_account_type=account["account_type"], limit=5,
    )
    portal_unread = unread_count(
        db, portal_account_id=account["id"],
        portal_account_type=account["account_type"],
    )
    return render_template("portal/home.html", documents=documents, marks=marks, videos=videos,
                           student_stats=student_stats,
                           recent_notifications=portal_notifications,
                           unread_notification_count=portal_unread)


@bp.route("/notifications")
@portal_required
def notifications():
    account = g.portal_account
    db = get_db()
    rows = list_notifications(
        db, portal_account_id=account["id"],
        portal_account_type=account["account_type"], limit=100,
    )
    return render_template(
        "portal/notifications.html", rows=rows,
        unread=unread_count(
            db, portal_account_id=account["id"],
            portal_account_type=account["account_type"],
        ),
    )


@bp.route("/notifications/<int:notification_id>/read", methods=("POST",))
@portal_required
def mark_notification_read(notification_id):
    db = get_db()
    mark_in_app_notification_read(
        db, notification_id, portal_account_id=g.portal_account["id"]
    )
    db.commit()
    return redirect(url_for("portal.notifications"))


def _student_online_test_or_404(db, quiz_id):
    if g.portal_account["account_type"] != "student":
        abort(403)
    quiz = db.execute(
        """SELECT q.*, c.name AS class_name FROM online_quizzes q
           JOIN classes c ON c.id = q.class_id
           WHERE q.id = ? AND q.class_id = ? AND q.status = 'published'""",
        (quiz_id, g.portal_account["class_id"]),
    ).fetchone()
    if quiz is None:
        abort(404)
    return quiz


@bp.route("/quizzes")
@portal_required
def quizzes():
    if g.portal_account["account_type"] != "student":
        abort(403)
    db = get_db()
    reconcile_expired_quizzes(db, current_app.config["TIMEZONE"])
    db.commit()
    rows = db.execute(
        """SELECT q.id, q.title, q.subject, q.instructions, q.published_at,
                  q.starts_at, q.duration_minutes,
                  COUNT(DISTINCT question.id) AS question_count,
                  attempt.id AS attempt_id, attempt.score, attempt.max_score,
                  attempt.status AS attempt_status,
                  attempt.submitted_at
           FROM online_quizzes q
           LEFT JOIN online_quiz_questions question ON question.quiz_id = q.id
           LEFT JOIN online_quiz_attempts attempt
             ON attempt.quiz_id = q.id AND attempt.student_id = ?
           WHERE q.class_id = ? AND q.status = 'published'
           GROUP BY q.id ORDER BY q.published_at DESC, q.id DESC""",
        (g.portal_account["student_id"], g.portal_account["class_id"]),
    ).fetchall()
    now = local_now(current_app.config["TIMEZONE"])
    quizzes = []
    for row in rows:
        quiz = dict(row)
        quiz["window_state"] = quiz_window(row, now)
        if row["starts_at"]:
            start = parse_quiz_start(row["starts_at"], current_app.config["TIMEZONE"])
            quiz["schedule_label"] = start.strftime("%b %d, %Y at %I:%M %p %Z")
        else:
            quiz["schedule_label"] = "Not scheduled"
        quizzes.append(quiz)
    return render_template("portal/quizzes.html", quizzes=quizzes)


@bp.route("/quizzes/<int:quiz_id>", methods=("GET", "POST"))
@portal_required
def take_quiz(quiz_id):
    db = get_db()
    quiz = _student_online_test_or_404(db, quiz_id)
    reconcile_expired_quizzes(db, current_app.config["TIMEZONE"])
    db.commit()
    now = local_now(current_app.config["TIMEZONE"])
    window_state = quiz_window(quiz, now)
    attempt = db.execute(
        """SELECT id, score, max_score, submitted_at, status, started_at,
                  deadline_at, violation_count FROM online_quiz_attempts
           WHERE quiz_id = ? AND student_id = ?""",
        (quiz_id, g.portal_account["student_id"]),
    ).fetchone()
    if attempt is not None and attempt["status"] == "in_progress":
        deadline = datetime.fromisoformat(attempt["deadline_at"])
        if now >= deadline:
            close_attempt(
                db, attempt, status="expired", quiz_id=quiz_id,
                student_id=g.portal_account["student_id"], quiz_title=quiz["title"],
            )
            db.commit()
            attempt = db.execute(
                """SELECT id, score, max_score, submitted_at, status, started_at,
                          deadline_at, violation_count FROM online_quiz_attempts
                   WHERE quiz_id = ? AND student_id = ?""",
                (quiz_id, g.portal_account["student_id"]),
            ).fetchone()
    questions = db.execute(
        """SELECT id, position, prompt, option_a, option_b, option_c, option_d, points
           FROM online_quiz_questions WHERE quiz_id = ? ORDER BY position, id""",
        (quiz_id,),
    ).fetchall()
    if not questions:
        abort(404)
    if attempt is not None and attempt["status"] != "in_progress":
        if request.method == "POST":
            flash("This online test attempt has already ended.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        return render_template(
            "portal/quiz.html", quiz=quiz, questions=(), attempt=attempt,
            window_state=window_state, schedule_label=quiz["starts_at"],
        )
    if request.method == "POST" and request.form.get("begin_test") == "1":
        if window_state != "open":
            flash("This test is not available to start right now.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        if request.form.get("fullscreen_confirmed") != "1":
            flash("Enter fullscreen before beginning the test.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        try:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT id FROM online_quiz_attempts WHERE quiz_id = ? AND student_id = ?",
                (quiz_id, g.portal_account["student_id"]),
            ).fetchone()
            if existing is not None:
                db.rollback()
                return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
            fresh_quiz = _student_online_test_or_404(db, quiz_id)
            now = local_now(current_app.config["TIMEZONE"])
            if quiz_window(fresh_quiz, now) != "open":
                db.rollback()
                flash("This test is not available to start right now.", "error")
                return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
            start = parse_quiz_start(
                fresh_quiz["starts_at"], current_app.config["TIMEZONE"]
            )
            scheduled_deadline = start + timedelta(minutes=fresh_quiz["duration_minutes"])
            deadline = min(now + timedelta(minutes=fresh_quiz["duration_minutes"]),
                           scheduled_deadline)
            max_score = sum(question["points"] for question in questions)
            db.execute(
                """INSERT INTO online_quiz_attempts
                   (quiz_id, student_id, score, max_score, submitted_at, status,
                    started_at, deadline_at)
                   VALUES (?, ?, 0, ?, ?, 'in_progress', ?, ?)""",
                (quiz_id, g.portal_account["student_id"], max_score, "",
                 now.isoformat(timespec="seconds"), deadline.isoformat(timespec="seconds")),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            existing = db.execute(
                "SELECT 1 FROM online_quiz_attempts WHERE quiz_id = ? AND student_id = ?",
                (quiz_id, g.portal_account["student_id"]),
            ).fetchone()
            if existing is None:
                raise
            flash("An attempt for this test has already been created.", "error")
        except Exception:
            db.rollback()
            raise
        return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
    if attempt is None:
        if request.method == "POST":
            flash("Begin the test before submitting answers.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        return render_template(
            "portal/quiz.html", quiz=quiz, questions=(), attempt=None,
            window_state=window_state, schedule_label=quiz["starts_at"],
        )
    if request.method == "POST":
        if attempt["status"] != "in_progress":
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        if request.form.get("fullscreen_confirmed") != "1":
            flash("Enter fullscreen before submitting your answers.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        if now >= datetime.fromisoformat(attempt["deadline_at"]):
            close_attempt(
                db, attempt, status="expired", quiz_id=quiz_id,
                student_id=g.portal_account["student_id"], quiz_title=quiz["title"],
            )
            db.commit()
            flash("The test time has ended. Your attempt is closed.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        expected = {str(question["id"]) for question in questions}
        submitted = {
            key[len("answer_"):]
            for key in request.form
            if key.startswith("answer_")
        }
        answers = {}
        for question_id in expected & submitted:
            values = request.form.getlist(f"answer_{question_id}")
            if len(values) == 1 and values[0] in ("A", "B", "C", "D"):
                answers[question_id] = values[0]
        if expected != submitted or len(answers) != len(questions):
            flash("Choose one answer for every question before submitting.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))

        try:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                """SELECT status, starts_at, duration_minutes FROM online_quizzes
                   WHERE id = ? AND class_id = ?""",
                (quiz_id, g.portal_account["class_id"]),
            ).fetchone()
            if current is None or current["status"] != "published":
                db.rollback()
                abort(404)
            existing = db.execute(
                """SELECT id, status, deadline_at, max_score FROM online_quiz_attempts
                   WHERE quiz_id = ? AND student_id = ?""",
                (quiz_id, g.portal_account["student_id"]),
            ).fetchone()
            submit_now = local_now(current_app.config["TIMEZONE"])
            if (existing is None or existing["status"] != "in_progress"
                    or submit_now >= datetime.fromisoformat(existing["deadline_at"])
                    or quiz_window(current, submit_now) != "open"):
                db.rollback()
                flash("This test attempt is no longer available.", "error")
                return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
            key_rows = db.execute(
                """SELECT id, correct_option, points FROM online_quiz_questions
                   WHERE quiz_id = ? ORDER BY position, id""",
                (quiz_id,),
            ).fetchall()
            if {str(row["id"]) for row in key_rows} != expected:
                db.rollback()
                abort(409)
            max_score = sum(row["points"] for row in key_rows)
            score = sum(
                row["points"] for row in key_rows
                if answers[str(row["id"])] == row["correct_option"]
            )
            attempt_id = existing["id"]
            db.execute(
                """UPDATE online_quiz_attempts
                   SET score = ?, max_score = ?, submitted_at = ?, status = 'submitted'
                   WHERE id = ? AND status = 'in_progress'""",
                (score, max_score, utcnow(), attempt_id),
            )
            db.executemany(
                """INSERT INTO online_quiz_answers
                   (attempt_id, quiz_id, question_id, selected_option)
                   VALUES (?, ?, ?, ?)""",
                [
                    (attempt_id, quiz_id, int(question_id), selected_option)
                    for question_id, selected_option in answers.items()
                ],
            )
            notify_online_test_result(
                db, g.portal_account["student_id"], quiz_id=quiz_id,
                title=quiz["title"], score=score, max_score=max_score,
                status="submitted", link=url_for("portal.home"),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("You have already submitted this online test.", "error")
            return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))
        except Exception:
            db.rollback()
            raise
        flash("Your answers have been submitted.", "success")
        return redirect(url_for("portal.take_quiz", quiz_id=quiz_id))

    return render_template(
        "portal/quiz.html", quiz=quiz, questions=questions, attempt=attempt,
        window_state=window_state, schedule_label=quiz["starts_at"],
    )


@bp.route("/quizzes/<int:quiz_id>/violation", methods=("POST",))
@portal_required
def report_quiz_violation(quiz_id):
    db = get_db()
    quiz = _student_online_test_or_404(db, quiz_id)
    reason = request.form.get("reason", "focus_lost").strip()[:40]
    try:
        db.execute("BEGIN IMMEDIATE")
        attempt = db.execute(
            """SELECT id, status, max_score FROM online_quiz_attempts
               WHERE quiz_id = ? AND student_id = ?""",
            (quiz_id, g.portal_account["student_id"]),
        ).fetchone()
        if attempt is not None and attempt["status"] == "in_progress":
            db.execute(
                """UPDATE online_quiz_attempts
                   SET status = 'violation', score = 0, submitted_at = ?,
                       violation_count = violation_count + 1, violation_reason = ?
                   WHERE id = ? AND status = 'in_progress'""",
                (utcnow(), reason, attempt["id"]),
            )
            notify_online_test_result(
                db, g.portal_account["student_id"], quiz_id=quiz_id,
                title=quiz["title"], score=0, max_score=attempt["max_score"],
                status="violation", link=url_for("portal.home"),
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return jsonify({"ok": True})


def _portal_lesson(lesson_id):
    lesson = get_db().execute(
        """SELECT v.*, c.name AS class_name FROM video_lessons v
           JOIN classes c ON c.id = v.class_id WHERE v.id = ?""",
        (lesson_id,),
    ).fetchone()
    if lesson is None:
        abort(404)
    if lesson["class_id"] != g.portal_account["class_id"]:
        abort(403)
    return lesson


@bp.route("/videos/<int:lesson_id>", methods=("GET", "POST"))
@portal_required
def video_lesson(lesson_id):
    lesson = _portal_lesson(lesson_id)
    if request.method == "POST":
        if g.portal_account["account_type"] != "student":
            abort(403)
        note = request.form.get("note", "").strip()
        if len(note) > 5000:
            flash("Your lesson note must be at most 5000 characters.", "error")
        else:
            db = get_db()
            if note:
                db.execute(
                    """INSERT INTO video_notes (video_id, student_id, note, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT (video_id, student_id) DO UPDATE SET
                           note = excluded.note, updated_at = excluded.updated_at""",
                    (lesson_id, g.portal_account["student_id"], note, utcnow()),
                )
            else:
                db.execute(
                    "DELETE FROM video_notes WHERE video_id = ? AND student_id = ?",
                    (lesson_id, g.portal_account["student_id"]),
                )
            db.commit()
            flash("Your private lesson notes have been saved.", "success")
            return redirect(url_for("portal.video_lesson", lesson_id=lesson_id))

    account = g.portal_account
    progress = get_db().execute(
        "SELECT * FROM video_progress WHERE video_id = ? AND student_id = ?",
        (lesson_id, account["student_id"]),
    ).fetchone()
    note = None
    if account["account_type"] == "student":
        note = get_db().execute(
            "SELECT note, updated_at FROM video_notes WHERE video_id = ? AND student_id = ?",
            (lesson_id, account["student_id"]),
        ).fetchone()
    progress_percent = round(min(
        100, progress["furthest_seconds"] * 100 / (lesson["duration_minutes"] * 60)
    ), 1) if progress else 0
    return render_template("portal/video_lesson.html", lesson=lesson, progress=progress,
                           progress_percent=progress_percent, note=note)


@bp.route("/videos/<int:lesson_id>/progress", methods=("POST",))
@portal_required
def save_video_progress(lesson_id):
    if g.portal_account["account_type"] != "student":
        abort(403)
    lesson = _portal_lesson(lesson_id)
    try:
        position = float(request.form.get("position_seconds", ""))
        played = float(request.form.get("played_seconds", ""))
        if (not math.isfinite(position) or not math.isfinite(played)
                or position < 0 or played < 0 or played > 30):
            raise ValueError
    except ValueError:
        abort(400, description="Invalid video progress values.")
    duration = lesson["duration_minutes"] * 60
    position = min(position, duration)
    db = get_db()
    student_id = g.portal_account["student_id"]
    now = utcnow()
    try:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT * FROM video_progress WHERE video_id = ? AND student_id = ?",
            (lesson_id, student_id),
        ).fetchone()
        watched_seconds = (previous["watched_seconds"] if previous else 0) + played
        furthest_seconds = max(previous["furthest_seconds"] if previous else 0, position)
        completion_threshold = duration * 0.8
        completed_at = (
            previous["completed_at"] if previous and previous["completed_at"]
            else now if watched_seconds >= completion_threshold
            and furthest_seconds >= duration * 0.9 else None
        )
        db.execute(
            """INSERT INTO video_progress
               (video_id, student_id, position_seconds, furthest_seconds, watched_seconds,
                updated_at, completed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (video_id, student_id) DO UPDATE SET
                   position_seconds = excluded.position_seconds,
                   furthest_seconds = excluded.furthest_seconds,
                   watched_seconds = excluded.watched_seconds,
                   updated_at = excluded.updated_at,
                   completed_at = excluded.completed_at""",
            (lesson_id, student_id, position, furthest_seconds, watched_seconds, now, completed_at),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return jsonify({
        "progress_percent": round(min(100, furthest_seconds * 100 / duration), 1),
        "completed": completed_at is not None,
    })


@bp.route("/videos/<int:lesson_id>/stream")
@portal_required
def stream_portal_video(lesson_id):
    lesson = _portal_lesson(lesson_id)
    path = video_storage_path(lesson["video_storage_key"])
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype=lesson["video_content_type"], conditional=True,
                     download_name=lesson["video_filename"])


@bp.route("/videos/<int:lesson_id>/pdf")
@portal_required
def download_lesson_pdf(lesson_id):
    lesson = _portal_lesson(lesson_id)
    if not lesson["pdf_storage_key"]:
        abort(404)
    path = video_storage_path(lesson["pdf_storage_key"])
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype="application/pdf", as_attachment=True,
                     download_name=lesson["pdf_filename"])


@bp.route("/student-photo")
@portal_required
def student_photo():
    return send_profile_photo(g.portal_account["student_photo_key"])


@bp.route("/feedback", methods=("GET", "POST"))
@portal_required
def student_feedback():
    if g.portal_account["account_type"] != "student":
        abort(403)
    db = get_db()
    student_id = g.portal_account["student_id"]
    if request.method == "POST":
        question_id = to_int(request.form.get("question_id"))
        response = request.form.get("response", "").strip()
        if not question_id or not response or len(response) > 5000:
            flash("Enter a response of 1 to 5000 characters.", "error")
            return redirect(url_for("portal.student_feedback"))
        now = utcnow()
        try:
            db.execute("BEGIN IMMEDIATE")
            question = db.execute(
                """SELECT id FROM feedback_questions
                   WHERE id = ? AND is_active = 1 AND (class_id IS NULL OR class_id = ?)
                     AND (closes_at IS NULL OR closes_at > ?)""",
                (question_id, g.portal_account["class_id"], now),
            ).fetchone()
            if question is None:
                db.rollback()
                flash("This feedback question is no longer available.", "error")
                return redirect(url_for("portal.student_feedback"))
            existing = db.execute(
                "SELECT id FROM feedback_responses WHERE question_id = ? AND student_id = ?",
                (question_id, student_id),
            ).fetchone()
            if existing:
                db.execute(
                    "UPDATE feedback_responses SET response = ?, updated_at = ? WHERE id = ?",
                    (response, now, existing["id"]),
                )
            else:
                db.execute(
                    """INSERT INTO feedback_responses
                       (question_id, student_id, response, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (question_id, student_id, response, now, now),
                )
            db.commit()
        except Exception:
            db.rollback()
            raise
        flash("Your feedback was sent to the school.", "success")
        return redirect(url_for("portal.student_feedback"))

    questions = db.execute(
        """SELECT q.id, q.question, q.closes_at, r.response
           FROM feedback_questions q
           LEFT JOIN feedback_responses r
             ON r.question_id = q.id AND r.student_id = ?
           WHERE q.is_active = 1 AND (q.class_id IS NULL OR q.class_id = ?)
             AND (q.closes_at IS NULL OR q.closes_at > ?)
           ORDER BY q.created_at DESC, q.id DESC""",
        (student_id, g.portal_account["class_id"], utcnow()),
    ).fetchall()
    return render_template("portal/feedback.html", questions=questions)


@bp.route("/complaints", methods=("GET", "POST"))
@portal_required
def student_complaints():
    if g.portal_account["account_type"] != "student":
        abort(403)
    db = get_db()
    student_id = g.portal_account["student_id"]
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()
        if not 3 <= len(subject) <= 120 or not 10 <= len(message) <= 5000:
            flash("Enter a subject (3 to 120 characters) and details (10 to 5000 characters).", "error")
        else:
            now = utcnow()
            db.execute(
                """INSERT INTO student_complaints
                   (student_id, subject, message, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (student_id, subject, message, now, now),
            )
            db.commit()
            flash("Your complaint was sent privately to the school administration.", "success")
            return redirect(url_for("portal.student_complaints"))
    complaints = db.execute(
        """SELECT subject, message, status, created_at
           FROM student_complaints WHERE student_id = ? ORDER BY created_at DESC, id DESC""",
        (student_id,),
    ).fetchall()
    return render_template("portal/complaints.html", complaints=complaints)


@bp.route("/manage")
@permission_required("portal.manage")
def manage():
    rows = get_db().execute(
        """SELECT s.id, s.name, s.roll_no, s.guardian_name, s.guardian_phone,
                  c.name AS class_name,
                  MAX(CASE WHEN a.account_type = 'student' THEN a.username END) AS student_username,
                  MAX(CASE WHEN a.account_type = 'parent' THEN a.username END) AS parent_username
           FROM students s JOIN classes c ON c.id = s.class_id
           LEFT JOIN portal_accounts a ON a.student_id = s.id AND a.is_active = 1
           WHERE s.is_active = 1
           GROUP BY s.id ORDER BY c.name, LENGTH(s.roll_no), s.roll_no"""
    ).fetchall()
    return render_template("portal/manage.html", students=rows)


def _invite_configuration_error():
    if current_app.config["WHATSAPP_PROVIDER"] != "cloud_api":
        return "Set WHATSAPP_PROVIDER=cloud_api before sending portal invitations."
    if not current_app.config["WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME"]:
        return "Configure an approved WhatsApp portal-invitation template."
    parsed = urlparse(current_app.config["PORTAL_BASE_URL"])
    if (parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        return "Set PORTAL_BASE_URL to the public HTTPS address of this app."
    if not 1 <= current_app.config["PORTAL_INVITE_HOURS"] <= 168:
        return "PORTAL_INVITE_HOURS must be between 1 and 168."
    if current_app.extensions["whatsapp_provider"].name != "cloud_api":
        return "The WhatsApp Cloud API provider is not active."
    return None


@bp.route("/manage/<int:student_id>/invite", methods=("POST",))
@permission_required("portal.manage")
def send_invite(student_id):
    account_type = request.form.get("account_type", "")
    if account_type not in _INVITE_TYPES:
        abort(400)
    error = _invite_configuration_error()
    if error:
        flash(error, "error")
        return redirect(url_for("portal.manage"))

    db = get_db()
    student = db.execute(
        "SELECT id, name, guardian_phone FROM students WHERE id = ? AND is_active = 1",
        (student_id,),
    ).fetchone()
    if student is None:
        abort(404)
    phone = student["guardian_phone"]
    if not is_valid_e164(phone):
        flash("A valid guardian WhatsApp number is required before inviting this account.", "error")
        return redirect(url_for("portal.manage"))

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(hours=current_app.config["PORTAL_INVITE_HOURS"])).isoformat(
        timespec="seconds")
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    created_at = utcnow()
    try:
        db.execute(
            """INSERT INTO portal_invites
               (student_id, account_type, token_hash, phone, created_by, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (student_id, account_type, token_hash, phone, g.user["id"], created_at, expires_at),
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        raise

    invite_url = f"{current_app.config['PORTAL_BASE_URL']}{url_for('portal.accept_invite', token=token)}"
    message = Outgoing(
        phone=phone,
        text=f"Set up the {account_type} Learn Aura account for {student['name']}: {invite_url}",
        template_params=(invite_url,),
        template_name=current_app.config["WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME"],
        template_lang=current_app.config["WHATSAPP_PORTAL_INVITE_TEMPLATE_LANG"],
    )
    try:
        result = current_app.extensions["whatsapp_provider"].send(message)
    except Exception as exc:  # provider failures must be recorded and reported
        result = None
        send_error = f"{type(exc).__name__}: {exc}"[:300]
    else:
        send_error = result.error if not result.ok else None
    if result is None or not result.ok:
        db.execute(
            "UPDATE portal_invites SET used_at = ?, error = ? WHERE token_hash = ?",
            (utcnow(), send_error or "WhatsApp invite could not be sent", token_hash),
        )
        db.commit()
        flash(f"Invite could not be sent: {send_error or 'WhatsApp send failed'}.", "error")
        return redirect(url_for("portal.manage"))

    try:
        db.execute("BEGIN")
        db.execute(
            """UPDATE portal_invites SET used_at = ?
               WHERE student_id = ? AND account_type = ? AND used_at IS NULL AND token_hash != ?""",
            (utcnow(), student_id, account_type, token_hash),
        )
        db.execute(
            "UPDATE portal_invites SET sent_at = ? WHERE token_hash = ?",
            (utcnow(), token_hash),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash(f"{account_type.title()} invitation sent to the guardian for {student['name']}.", "success")
    return redirect(url_for("portal.manage"))


def _valid_invite(db, token):
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    return db.execute(
        """SELECT i.*, s.name AS student_name
           FROM portal_invites i JOIN students s ON s.id = i.student_id
           WHERE i.token_hash = ? AND i.sent_at IS NOT NULL AND i.used_at IS NULL
          AND i.expires_at > ? AND s.is_active = 1 AND s.guardian_phone = i.phone""",
        (token_hash, utcnow()),
    ).fetchone()


@bp.route("/accept/<token>", methods=("GET", "POST"))
def accept_invite(token):
    db = get_db()
    invite = _valid_invite(db, token)
    if invite is None:
        abort(404)
    values = {"username": ""}
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        confirmation = request.form.get("confirm_password", "")
        errors = []
        if not _USERNAME_RE.fullmatch(username):
            errors.append("Username must be 3-32 letters, digits, dot, dash or underscore.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirmation:
            errors.append("Password confirmation does not match.")

        if not errors:
            try:
                db.execute("BEGIN IMMEDIATE")
                invite = _valid_invite(db, token)
                if invite is None:
                    db.rollback()
                    abort(404)
                existing = db.execute(
                    "SELECT id FROM portal_accounts WHERE student_id = ? AND account_type = ?",
                    (invite["student_id"], invite["account_type"]),
                ).fetchone()
                duplicate = db.execute(
                    "SELECT id FROM portal_accounts WHERE username = ? AND (? IS NULL OR id != ?)",
                    (username, existing["id"] if existing else None,
                     existing["id"] if existing else None),
                ).fetchone()
                if duplicate:
                    db.rollback()
                    errors.append("That username is already taken.")
                else:
                    if existing:
                        db.execute(
                            """UPDATE portal_accounts
                               SET username = ?, password_hash = ?, failed_attempts = 0,
                                   locked_until = NULL, is_active = 1
                               WHERE id = ?""",
                            (username, hash_password(password), existing["id"]),
                        )
                        account_id = existing["id"]
                    else:
                        account_id = db.execute(
                            """INSERT INTO portal_accounts
                               (student_id, account_type, username, password_hash, created_at)
                               VALUES (?, ?, ?, ?, ?)""",
                            (invite["student_id"], invite["account_type"], username,
                             hash_password(password), utcnow()),
                        ).lastrowid
                    changed = db.execute(
                        "UPDATE portal_invites SET used_at = ? WHERE id = ? AND used_at IS NULL",
                        (utcnow(), invite["id"]),
                    ).rowcount
                    if not changed:
                        db.rollback()
                        abort(404)
                    db.commit()
                    session.clear()
                    session["portal_account_id"] = account_id
                    session.permanent = True
                    return redirect(url_for("portal.home"))
            except sqlite3.IntegrityError:
                db.rollback()
                errors.append("That username is already taken.")
        for error in errors:
            flash(error, "error")
        values["username"] = username
    return render_template("portal/accept.html", invite=invite, form=values)


@bp.route("/download/<int:document_id>")
@portal_required
def download_document(document_id):
    from ..study.files import send_document

    document = get_db().execute(
        "SELECT * FROM study_documents WHERE id = ?", (document_id,)
    ).fetchone()
    if document is None:
        abort(404)
    if document["class_id"] != g.portal_account["class_id"]:
        abort(403)
    return send_document(document)
