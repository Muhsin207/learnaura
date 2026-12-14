"""Notification queue: decide who to message, then deliver with retries.

Cloud API delivery uses two steps:
  1. `queue_absence_notifications` runs INSIDE the finalize transaction, so the
     attendance and the "who must be told" list always commit together.
  2. `dispatch_pending` runs AFTER that commit. A WhatsApp outage can never undo
     attendance; failed rows simply stay in the table and can be retried.

Click-to-chat mode skips the queue because only a human can confirm sending.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from ..utils import is_valid_e164, utcnow
from .whatsapp import Outgoing

MAX_ATTEMPTS = 3
MAX_BROADCAST_ATTEMPTS = 3
MAX_BROADCAST_LENGTH = 1000
STALE_CLAIM_MINUTES = 10   # a row stuck in 'sending' this long is considered abandoned


def build_message(guardian_name, student_name, class_name, session_date, title) -> str:
    greeting = guardian_name or "Parent/Guardian"
    period = "" if title == "Full day" else f" ({title})"
    return (f"Dear {greeting}, {student_name} of {class_name} was marked absent "
            f"on {session_date}{period}. Please contact the school if this is unexpected.")


def describe_outcome(prefix: str, outcome: dict) -> str:
    """Human-readable one-liner for flash messages."""
    text = f"{prefix}: {outcome['sent']} sent, {outcome['failed']} failed"
    if outcome["deferred"]:
        text += f", {outcome['deferred']} still queued (use Retry to continue)"
    return text + "."


def get_absence_recipients(db, session_id: int):
    """Return absent students and guardian details for manual links or API sends."""
    return db.execute(
        """SELECT st.id AS student_id, st.name AS student_name, st.guardian_name,
                  st.guardian_phone, c.name AS class_name, s.session_date, s.title
           FROM attendance_records r
           JOIN students st            ON st.id = r.student_id
           JOIN attendance_sessions s  ON s.id = r.session_id
           JOIN classes c              ON c.id = s.class_id
           WHERE r.session_id = ? AND r.status = 'absent'
           ORDER BY LENGTH(st.roll_no), st.roll_no""",
        (session_id,),
    ).fetchall()


def queue_absence_notifications(db, session_id: int) -> int:
    """Create one notification per absent student. Does NOT commit. Returns rows created."""
    now, created = utcnow(), 0
    for row in get_absence_recipients(db, session_id):
        message = build_message(row["guardian_name"], row["student_name"], row["class_name"],
                                row["session_date"], row["title"])
        phone_ok = is_valid_e164(row["guardian_phone"])
        # Unsendable numbers are recorded as exhausted failures so they show up in the log.
        cursor = db.execute(
            """INSERT OR IGNORE INTO notifications
                   (session_id, student_id, phone, message, status, attempts, error,
                    created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, row["student_id"], row["guardian_phone"], message,
             "pending" if phone_ok else "failed",
             0 if phone_ok else MAX_ATTEMPTS,
             None if phone_ok else "Guardian phone number is missing or invalid",
             now, now),
        )
        created += cursor.rowcount     # 0 when the (session, student) row already existed
    return created


def dispatch_pending(db, provider, session_id=None, include_failed=False,
                     time_budget=None) -> dict:
    """Send queued notifications and record the outcome of each one individually.

    `time_budget` (seconds) stops starting new sends once exceeded; the rest stay
    queued and are reported as "deferred". `None` means no limit (use for cron jobs).
    """
    started = time.monotonic()
    statuses = ("pending", "failed") if include_failed else ("pending",)
    marks = ",".join("?" * len(statuses))
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=STALE_CLAIM_MINUTES)
              ).isoformat(timespec="seconds")
    eligible = f"""attempts < ? AND (status IN ({marks}) OR (status = 'sending' AND updated_at < ?))"""
    params = [MAX_ATTEMPTS, *statuses, cutoff]

    scope, scope_params = "", []
    if session_id is not None:
        scope, scope_params = " AND session_id = ?", [session_id]

    ids = [r["id"] for r in db.execute(
        f"SELECT id FROM notifications WHERE {eligible}{scope} ORDER BY id", params + scope_params)]

    result = {"sent": 0, "failed": 0, "deferred": 0}
    for position, notification_id in enumerate(ids):
        if time_budget is not None and time.monotonic() - started >= time_budget:
            result["deferred"] = len(ids) - position
            break
        # Claim the row first so two concurrent dispatchers can never both send it.
        claimed = db.execute(
            f"""UPDATE notifications SET status = 'sending', attempts = attempts + 1, updated_at = ?
                WHERE id = ? AND {eligible}""",
            [utcnow(), notification_id, *params],
        ).rowcount
        db.commit()
        if not claimed:
            continue

        row = db.execute(
            """SELECT n.phone, n.message, st.name AS student_name, c.name AS class_name,
                      s.session_date
               FROM notifications n
               JOIN students st ON st.id = n.student_id
               JOIN attendance_sessions s ON s.id = n.session_id
               JOIN classes c ON c.id = s.class_id
               WHERE n.id = ?""", (notification_id,)).fetchone()

        outgoing = Outgoing(phone=row["phone"], text=row["message"],
                            template_params=(row["student_name"], row["class_name"],
                                             row["session_date"]))
        try:
            outcome = provider.send(outgoing)
            ok, message_id, error = outcome.ok, outcome.message_id, outcome.error
        except Exception as exc:  # noqa: BLE001 - one bad send must not stop the batch
            ok, message_id, error = False, None, f"{type(exc).__name__}: {exc}"[:300]

        now = utcnow()
        if ok:
            db.execute("""UPDATE notifications SET status = 'sent', provider_message_id = ?,
                          error = NULL, sent_at = ?, updated_at = ? WHERE id = ?""",
                       (message_id, now, now, notification_id))
            result["sent"] += 1
        else:
            db.execute("""UPDATE notifications SET status = 'failed', error = ?, updated_at = ?
                          WHERE id = ?""", (error or "Unknown error", now, notification_id))
            result["failed"] += 1
        db.commit()
    return result


class BroadcastError(Exception):
    """A user-correctable problem with a parent announcement."""


def queue_class_broadcast(db, class_id: int, user_id: int, message: str) -> int:
    """Create an announcement and recipient rows. Does not commit."""
    if db.execute("SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
        raise BroadcastError("Select a valid class.")
    students = db.execute(
        """SELECT id, guardian_phone FROM students
           WHERE class_id = ? AND is_active = 1 ORDER BY id""", (class_id,)).fetchall()
    if not students:
        raise BroadcastError("There are no active students in this class.")

    now = utcnow()
    cursor = db.execute(
        """INSERT INTO whatsapp_broadcasts (class_id, created_by, message, created_at)
           VALUES (?, ?, ?, ?)""", (class_id, user_id, message, now))
    broadcast_id = cursor.lastrowid
    for student in students:
        phone = student["guardian_phone"] or ""
        valid = is_valid_e164(phone)
        db.execute(
            """INSERT INTO whatsapp_broadcast_recipients
                   (broadcast_id, student_id, phone, status, attempts, error, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (broadcast_id, student["id"], phone, "pending" if valid else "failed",
             0 if valid else MAX_BROADCAST_ATTEMPTS,
             None if valid else "Guardian WhatsApp number is missing or invalid", now, now))
    return broadcast_id


def dispatch_broadcast(db, provider, broadcast_id: int, template_name="",
                       template_lang="en", include_failed=False, time_budget=None) -> dict:
    """Send queued announcement recipients and persist each result."""
    started = time.monotonic()
    statuses = ("pending", "failed") if include_failed else ("pending",)
    marks = ",".join("?" * len(statuses))
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=STALE_CLAIM_MINUTES)
              ).isoformat(timespec="seconds")
    eligible = (f"attempts < ? AND (status IN ({marks}) OR "
                "(status = 'sending' AND updated_at < ?))")
    params = [MAX_BROADCAST_ATTEMPTS, *statuses, cutoff]
    ids = [row["id"] for row in db.execute(
        f"""SELECT id FROM whatsapp_broadcast_recipients
            WHERE broadcast_id = ? AND {eligible} ORDER BY id""",
        [broadcast_id, *params])]

    result = {"sent": 0, "failed": 0, "deferred": 0}
    for position, recipient_id in enumerate(ids):
        if time_budget is not None and time.monotonic() - started >= time_budget:
            result["deferred"] = len(ids) - position
            break
        claimed = db.execute(
            f"""UPDATE whatsapp_broadcast_recipients
                SET status = 'sending', attempts = attempts + 1, updated_at = ?
                WHERE id = ? AND {eligible}""",
            [utcnow(), recipient_id, *params]).rowcount
        db.commit()
        if not claimed:
            continue

        row = db.execute(
            """SELECT r.phone, b.message FROM whatsapp_broadcast_recipients r
               JOIN whatsapp_broadcasts b ON b.id = r.broadcast_id WHERE r.id = ?""",
            (recipient_id,)).fetchone()
        outgoing = Outgoing(
            phone=row["phone"], text=row["message"],
            template_params=(row["message"],), template_name=template_name,
            template_lang=template_lang or None)
        try:
            outcome = provider.send(outgoing)
            ok, message_id, error = outcome.ok, outcome.message_id, outcome.error
        except Exception as exc:  # noqa: BLE001 - one bad send must not stop the batch
            ok, message_id, error = False, None, f"{type(exc).__name__}: {exc}"[:300]

        now = utcnow()
        if ok:
            db.execute(
                """UPDATE whatsapp_broadcast_recipients
                   SET status = 'sent', provider_message_id = ?, error = NULL,
                       sent_at = ?, updated_at = ? WHERE id = ?""",
                (message_id, now, now, recipient_id))
            result["sent"] += 1
        else:
            db.execute(
                """UPDATE whatsapp_broadcast_recipients
                   SET status = 'failed', error = ?, updated_at = ? WHERE id = ?""",
                (error or "Unknown error", now, recipient_id))
            result["failed"] += 1
        db.commit()
    return result


def queue_teacher_daily_report(db, report_date, user_id: int) -> int:
    """Queue one attendance summary for each teacher scheduled on the given date."""
    date_text = report_date.isoformat()
    now = utcnow()
    db.execute(
        """INSERT OR IGNORE INTO teacher_daily_reports (report_date, created_by, created_at)
           VALUES (?, ?, ?)""",
        (date_text, user_id, now),
    )
    report_id = db.execute(
        "SELECT id FROM teacher_daily_reports WHERE report_date = ?",
        (date_text,),
    ).fetchone()["id"]

    teachers = db.execute(
        """SELECT DISTINCT u.id, u.phone
           FROM class_timetable t JOIN users u ON u.id = t.teacher_id
           WHERE t.weekday = ? AND u.role = 'teacher' AND u.is_active = 1
           ORDER BY u.id""",
        (report_date.weekday(),),
    ).fetchall()
    for teacher in teachers:
        summary = db.execute(
            """WITH assigned_classes AS (
                   SELECT DISTINCT class_id FROM class_timetable
                   WHERE teacher_id = ? AND weekday = ?
               )
               SELECT COUNT(DISTINCT c.id) AS scheduled_classes,
                      COUNT(DISTINCT CASE WHEN s.id IS NOT NULL THEN c.id END) AS classes_with_sheets,
                      COUNT(DISTINCT s.id) AS session_count,
                      COUNT(DISTINCT CASE WHEN s.status = 'finalized' THEN s.id END) AS finalized_count,
                      COALESCE(SUM(r.status = 'present'), 0) AS present_count,
                      COALESCE(SUM(r.status = 'late'), 0) AS late_count,
                      COALESCE(SUM(r.status = 'absent'), 0) AS absent_count
               FROM assigned_classes a
               JOIN classes c ON c.id = a.class_id
               LEFT JOIN attendance_sessions s
                 ON s.class_id = c.id AND s.session_date = ?
               LEFT JOIN attendance_records r ON r.session_id = s.id""",
            (teacher["id"], report_date.weekday(), date_text),
        ).fetchone()
        missing_sheets = summary["scheduled_classes"] - summary["classes_with_sheets"]
        message = (
            f"Learn Aura attendance summary for {date_text}: "
            f"{summary['finalized_count']} of {summary['session_count']} session(s) finalized; "
            f"present {summary['present_count']}, late {summary['late_count']}, "
            f"absent {summary['absent_count']}."
        )
        if missing_sheets:
            message += f" {missing_sheets} scheduled class(es) have no attendance sheet."
        phone = teacher["phone"] or ""
        valid_phone = is_valid_e164(phone)
        db.execute(
            """INSERT OR IGNORE INTO teacher_daily_report_recipients
               (report_id, teacher_id, phone, message, status, attempts, error, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (report_id, teacher["id"], phone, message,
             "pending" if valid_phone else "failed",
             0 if valid_phone else MAX_ATTEMPTS,
             None if valid_phone else "Teacher WhatsApp number is missing or invalid",
             now, now),
        )
        if valid_phone:
            db.execute(
                """UPDATE teacher_daily_report_recipients
                   SET phone = ?, message = ?, status = 'pending', attempts = 0,
                       error = NULL, updated_at = ?
                   WHERE report_id = ? AND teacher_id = ? AND status = 'failed'
                     AND error = 'Teacher WhatsApp number is missing or invalid'""",
                (phone, message, now, report_id, teacher["id"]),
            )
    db.commit()
    return report_id


def dispatch_teacher_daily_report(db, provider, report_id: int, template_name: str,
                                  template_lang: str = "en", include_failed: bool = True,
                                  time_budget=None) -> dict:
    """Dispatch an idempotent daily teacher report queue through the WhatsApp provider."""
    started = time.monotonic()
    statuses = ("pending", "failed") if include_failed else ("pending",)
    marks = ",".join("?" * len(statuses))
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=STALE_CLAIM_MINUTES)
              ).isoformat(timespec="seconds")
    eligible = (f"attempts < ? AND (status IN ({marks}) OR "
                "(status = 'sending' AND updated_at < ?))")
    params = [MAX_ATTEMPTS, *statuses, cutoff]
    ids = [row["id"] for row in db.execute(
        f"""SELECT id FROM teacher_daily_report_recipients
            WHERE report_id = ? AND {eligible} ORDER BY id""",
        [report_id, *params],
    )]

    result = {"sent": 0, "failed": 0, "deferred": 0}
    for position, recipient_id in enumerate(ids):
        if time_budget is not None and time.monotonic() - started >= time_budget:
            result["deferred"] = len(ids) - position
            break
        claimed = db.execute(
            f"""UPDATE teacher_daily_report_recipients
                SET status = 'sending', attempts = attempts + 1, updated_at = ?
                WHERE id = ? AND {eligible}""",
            [utcnow(), recipient_id, *params],
        ).rowcount
        db.commit()
        if not claimed:
            continue

        row = db.execute(
            """SELECT phone, message FROM teacher_daily_report_recipients WHERE id = ?""",
            (recipient_id,),
        ).fetchone()
        outgoing = Outgoing(
            phone=row["phone"], text=row["message"],
            template_params=(row["message"],), template_name=template_name,
            template_lang=template_lang or None,
        )
        try:
            outcome = provider.send(outgoing)
            ok, message_id, error = outcome.ok, outcome.message_id, outcome.error
        except Exception as exc:  # noqa: BLE001 - one bad send must not stop other teachers
            ok, message_id, error = False, None, f"{type(exc).__name__}: {exc}"[:300]

        now = utcnow()
        if ok:
            db.execute(
                """UPDATE teacher_daily_report_recipients
                   SET status = 'sent', provider_message_id = ?, error = NULL,
                       sent_at = ?, updated_at = ? WHERE id = ?""",
                (message_id, now, now, recipient_id),
            )
            result["sent"] += 1
        else:
            db.execute(
                """UPDATE teacher_daily_report_recipients
                   SET status = 'failed', error = ?, updated_at = ? WHERE id = ?""",
                (error or "Unknown error", now, recipient_id),
            )
            result["failed"] += 1
        db.commit()
    return result


def list_broadcasts(db, limit=50):
    return db.execute(
        """SELECT b.id, b.message, b.created_at, c.name AS class_name,
                  COUNT(r.id) AS recipient_count,
                  SUM(r.status = 'sent') AS sent_count,
                  SUM(r.status = 'failed') AS failed_count,
                  SUM(r.status IN ('pending', 'sending')) AS pending_count
           FROM whatsapp_broadcasts b
           JOIN classes c ON c.id = b.class_id
           JOIN whatsapp_broadcast_recipients r ON r.broadcast_id = b.id
           GROUP BY b.id ORDER BY b.id DESC LIMIT ?""", (limit,)).fetchall()
