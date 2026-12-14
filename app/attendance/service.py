"""Attendance business logic, separated from the routes so it can be tested directly."""
from __future__ import annotations

import sqlite3
from datetime import date

from ..notifications.service import queue_absence_notifications
from ..utils import utcnow

VALID_STATUSES = ("present", "absent", "late")


class AttendanceError(Exception):
    """A user-correctable problem; the message is safe to show to the user."""


def create_session(db, class_id, session_date, title, user_id, today: date) -> int:
    """`today` is the school's local date (passed in so the rule is testable)."""
    title = (title or "").strip() or "Full day"
    if len(title) > 80:
        raise AttendanceError("Title must be 80 characters or fewer.")
    try:
        day = date.fromisoformat(session_date)
    except (TypeError, ValueError):
        raise AttendanceError("Enter a valid date.") from None
    if day > today:
        raise AttendanceError("Attendance cannot be created for a future date.")
    if db.execute("SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
        raise AttendanceError("Select a valid class.")
    try:
        cursor = db.execute(
            """INSERT INTO attendance_sessions (class_id, session_date, title, created_by, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (class_id, day.isoformat(), title, user_id, utcnow()))
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        raise AttendanceError("A session for this class, date and title already exists.") from None
    return cursor.lastrowid


def get_session(db, session_id):
    return db.execute(
        """SELECT s.*, c.name AS class_name FROM attendance_sessions s
           JOIN classes c ON c.id = s.class_id WHERE s.id = ?""", (session_id,)).fetchone()


def list_sessions(db, limit: int = 100):
    return db.execute(
        """SELECT s.id, s.session_date, s.title, s.status, c.name AS class_name,
                  COALESCE(SUM(r.status = 'present'), 0) AS present_count,
                  COALESCE(SUM(r.status = 'late'), 0)    AS late_count,
                  COALESCE(SUM(r.status = 'absent'), 0)  AS absent_count
           FROM attendance_sessions s
           JOIN classes c ON c.id = s.class_id
           LEFT JOIN attendance_records r ON r.session_id = s.id
           GROUP BY s.id
           ORDER BY s.session_date DESC, s.id DESC LIMIT ?""", (limit,)).fetchall()


def list_today_scheduled_classes(db, teacher_id: int, today: date):
    """Return a teacher's scheduled classes for today, with any attendance sessions."""
    return db.execute(
        """SELECT c.id AS class_id, c.name AS class_name,
                  GROUP_CONCAT(DISTINCT t.start_time || '–' || t.end_time) AS periods,
                  GROUP_CONCAT(DISTINCT t.subject) AS subjects,
                  GROUP_CONCAT(DISTINCT NULLIF(t.room, '')) AS rooms,
                  s.id AS session_id, s.title AS session_title, s.status AS session_status
           FROM class_timetable t
           JOIN classes c ON c.id = t.class_id
           LEFT JOIN attendance_sessions s
             ON s.id = (
                 SELECT today_session.id FROM attendance_sessions today_session
                 WHERE today_session.class_id = c.id AND today_session.session_date = ?
                 ORDER BY CASE today_session.status WHEN 'open' THEN 0 ELSE 1 END,
                          today_session.id DESC
                 LIMIT 1
             )
           WHERE t.teacher_id = ? AND t.weekday = ?
           GROUP BY c.id
           ORDER BY MIN(t.start_time), c.name""",
        (today.isoformat(), teacher_id, today.weekday()),
    ).fetchall()


def is_scheduled_today(db, teacher_id: int, class_id: int, today: date) -> bool:
    return db.execute(
        """SELECT 1 FROM class_timetable
           WHERE teacher_id = ? AND class_id = ? AND weekday = ? LIMIT 1""",
        (teacher_id, class_id, today.weekday()),
    ).fetchone() is not None


def is_scheduled_now(db, teacher_id: int, class_id: int, today: date, current_time: str) -> bool:
    return db.execute(
        """SELECT 1 FROM class_timetable
           WHERE teacher_id = ? AND class_id = ? AND weekday = ?
             AND start_time <= ? AND end_time > ?
           LIMIT 1""",
        (teacher_id, class_id, today.weekday(), current_time, current_time),
    ).fetchone() is not None


def get_roster(db, session_id):
    """Active students of the session's class (plus any inactive ones already marked)."""
    return db.execute(
        """SELECT st.id, st.roll_no, st.name, r.status, r.auto_marked
           FROM attendance_sessions s
           JOIN students st ON st.class_id = s.class_id
           LEFT JOIN attendance_records r ON r.session_id = s.id AND r.student_id = st.id
           WHERE s.id = ? AND (st.is_active = 1 OR r.id IS NOT NULL)
           ORDER BY LENGTH(st.roll_no), st.roll_no""", (session_id,)).fetchall()


def parse_marks(form) -> dict:
    """Extract {student_id: status} from form fields named `status_<student_id>`."""
    marks = {}
    for key in form:
        if not key.startswith("status_"):
            continue
        try:
            student_id = int(key[len("status_"):])
        except ValueError:
            raise AttendanceError("Malformed attendance form.") from None
        status = form.get(key, "")
        if status == "":
            continue                       # left unmarked
        if status not in VALID_STATUSES:
            raise AttendanceError("Invalid attendance status submitted.")
        marks[student_id] = status
    return marks


def _require_open(session):
    if session is None:
        raise AttendanceError("Session not found.")
    if session["status"] != "open":
        raise AttendanceError("This session is finalized and can no longer be edited.")


def _apply_marks(db, session, marks: dict, user_id: int) -> None:
    """Upsert marks inside the caller's transaction (no commit here)."""
    allowed = {row["id"] for row in get_roster(db, session["id"])}
    now = utcnow()
    for student_id, status in marks.items():
        if student_id not in allowed:
            raise AttendanceError("A submitted student does not belong to this class.")
        db.execute(
            """INSERT INTO attendance_records
                   (session_id, student_id, status, marked_by, marked_at, auto_marked)
               VALUES (?, ?, ?, ?, ?, 0)
               ON CONFLICT (session_id, student_id) DO UPDATE SET
                   status = excluded.status, marked_by = excluded.marked_by,
                   marked_at = excluded.marked_at, auto_marked = 0""",
            (session["id"], student_id, status, user_id, now))


def save_marks(db, session_id: int, marks: dict, user_id: int) -> int:
    session = get_session(db, session_id)
    _require_open(session)
    try:
        _apply_marks(db, session, marks, user_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return len(marks)


def finalize_session(db, session_id: int, user_id: int, marks: dict | None = None,
                     queue_notifications: bool = True) -> dict:
    """Lock a session: save marks, auto-mark unmarked students, optionally queue messages.

    Everything happens in ONE transaction. Sending happens afterwards (see
    `notifications.service.dispatch_pending`) so a messaging outage cannot undo attendance.
    Manual click-to-chat mode skips the outbox because the app cannot confirm a human sent a link.
    """
    session = get_session(db, session_id)
    _require_open(session)
    try:
        if marks:
            _apply_marks(db, session, marks, user_id)

        # The status guard makes a double-click / second admin fail cleanly instead of
        # re-running the auto-absent and queue steps.
        locked = db.execute(
            """UPDATE attendance_sessions SET status = 'finalized', finalized_by = ?, finalized_at = ?
               WHERE id = ? AND status = 'open'""", (user_id, utcnow(), session_id)).rowcount
        if not locked:
            raise AttendanceError("This session was already finalized.")

        auto_marked = db.execute(
            """INSERT INTO attendance_records
                   (session_id, student_id, status, marked_by, marked_at, auto_marked)
               SELECT ?, st.id, 'absent', ?, ?, 1
               FROM students st
               WHERE st.class_id = ? AND st.is_active = 1
                 AND NOT EXISTS (SELECT 1 FROM attendance_records r
                                 WHERE r.session_id = ? AND r.student_id = st.id)""",
            (session_id, user_id, utcnow(), session["class_id"], session_id)).rowcount

        queued = queue_absence_notifications(db, session_id) if queue_notifications else 0
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"auto_marked": auto_marked, "queued": queued}
