"""Scheduling helpers for class-scoped online quizzes."""
from datetime import datetime, timedelta

from ..notifications.in_app import notify_online_test_result
from ..utils import local_now, utcnow


def parse_quiz_start(value, timezone_name):
    start = datetime.fromisoformat(value)
    if start.tzinfo is None:
        start = start.replace(tzinfo=local_now(timezone_name).tzinfo)
    return start


def quiz_window(quiz, now):
    if not quiz["starts_at"]:
        return "unscheduled"
    start = datetime.fromisoformat(quiz["starts_at"])
    if start.tzinfo is None:
        start = start.replace(tzinfo=now.tzinfo)
    end = start + timedelta(minutes=quiz["duration_minutes"])
    if now < start:
        return "upcoming"
    if now >= end:
        return "closed"
    return "open"


def close_attempt(db, attempt, *, status, quiz_id, student_id, quiz_title):
    if attempt["status"] != "in_progress":
        return
    db.execute(
        """UPDATE online_quiz_attempts
           SET status = ?, score = 0, submitted_at = ?
           WHERE id = ? AND status = 'in_progress'""",
        (status, utcnow(), attempt["id"]),
    )
    notify_online_test_result(
        db, student_id, quiz_id=quiz_id, title=quiz_title, score=0,
        max_score=attempt["max_score"], status=status,
        link="/portal/",
    )


def reconcile_expired_quizzes(db, timezone_name):
    now = local_now(timezone_name)
    quizzes = db.execute(
        """SELECT id, class_id, title, starts_at, duration_minutes
           FROM online_quizzes WHERE status = 'published' AND starts_at != ''"""
    ).fetchall()
    for quiz in quizzes:
        if quiz_window(quiz, now) != "closed":
            continue
        question_rows = db.execute(
            "SELECT points FROM online_quiz_questions WHERE quiz_id = ?",
            (quiz["id"],),
        ).fetchall()
        max_score = sum(row["points"] for row in question_rows)
        if max_score <= 0:
            continue
        start = parse_quiz_start(quiz["starts_at"], timezone_name)
        deadline = (start + timedelta(minutes=quiz["duration_minutes"])).isoformat(
            timespec="seconds"
        )
        students = db.execute(
            "SELECT id FROM students WHERE class_id = ? AND is_active = 1",
            (quiz["class_id"],),
        ).fetchall()
        for student in students:
            attempt = db.execute(
                """SELECT id, status, max_score FROM online_quiz_attempts
                   WHERE quiz_id = ? AND student_id = ?""",
                (quiz["id"], student["id"]),
            ).fetchone()
            if attempt is None:
                db.execute(
                    """INSERT OR IGNORE INTO online_quiz_attempts
                       (quiz_id, student_id, score, max_score, submitted_at, status, deadline_at)
                       VALUES (?, ?, 0, ?, ?, 'missed', ?)""",
                    (quiz["id"], student["id"], max_score, utcnow(), deadline),
                )
                notify_online_test_result(
                    db, student["id"], quiz_id=quiz["id"], title=quiz["title"],
                    score=0, max_score=max_score, status="missed",
                    link="/portal/",
                )
            elif attempt["status"] == "in_progress":
                close_attempt(
                    db, attempt, status="expired", quiz_id=quiz["id"],
                    student_id=student["id"], quiz_title=quiz["title"],
                )
