"""Persistence and class-scoped delivery for in-app notifications."""
import uuid

from ..utils import utcnow


AUTOMATIC_EVENTS = {
    "timetable_changed": "Weekly timetable changed",
    "study_material": "Study material uploaded",
    "video_lesson": "Video lesson uploaded",
    "class_test_result": "Class test result published",
    "online_test_scheduled": "Online test scheduled",
    "online_test_result": "Online test result available",
    "online_test_missed": "Online test missed",
    "attendance_absent": "Student marked absent",
}
PARENT_NOTIFICATION_EVENTS = (
    "attendance_absent", "class_test_result", "online_test_result", "online_test_missed",
)


def event_enabled(db, event_type):
    row = db.execute(
        "SELECT enabled FROM notification_preferences WHERE event_type = ?",
        (event_type,),
    ).fetchone()
    return row is None or bool(row["enabled"])


def _insert(db, *, event_type, title, body, link, event_key,
            user_id=None, portal_account_id=None, created_by=None):
    if user_id is not None:
        recipient = ("recipient_user_id", user_id)
        recipient_key = f"user:{user_id}"
    elif portal_account_id is not None:
        recipient = ("recipient_portal_account_id", portal_account_id)
        recipient_key = f"portal:{portal_account_id}"
    else:
        raise ValueError("A notification must have one recipient.")
    db.execute(
        f"""INSERT OR IGNORE INTO in_app_notifications
            ({recipient[0]}, created_by, event_type, title, body, link, event_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (recipient[1], created_by, event_type, title, body, link,
         f"{event_key}:{recipient_key}", utcnow()),
    )


def notify_class(db, class_id, *, event_type, event_key, title, body, link="",
                 include_students=True, include_parents=False, include_teachers=False,
                 extra_user_ids=(), created_by=None):
    if event_type != "announcement" and not event_enabled(db, event_type):
        return 0
    recipients = 0
    if include_students or include_parents:
        account_types = []
        if include_students:
            account_types.append("student")
        if include_parents:
            account_types.append("parent")
        placeholders = ",".join("?" for _ in account_types)
        rows = db.execute(
            f"""SELECT a.id FROM portal_accounts a
                JOIN students s ON s.id = a.student_id
                WHERE s.class_id = ? AND s.is_active = 1 AND a.is_active = 1
                  AND a.account_type IN ({placeholders})""",
            (class_id, *account_types),
        ).fetchall()
        for row in rows:
            _insert(
                db, event_type=event_type, event_key=event_key, title=title,
                body=body, link=link, portal_account_id=row["id"],
                created_by=created_by,
            )
            recipients += 1
    if include_teachers:
        rows = db.execute(
            """SELECT DISTINCT u.id FROM users u
               JOIN class_timetable t ON t.teacher_id = u.id
               WHERE t.class_id = ? AND u.role = 'teacher' AND u.is_active = 1""",
            (class_id,),
        ).fetchall()
        teacher_ids = {row["id"] for row in rows}
        teacher_ids.update(extra_user_ids)
        if teacher_ids:
            for user_id in teacher_ids:
                _insert(
                    db, event_type=event_type, event_key=event_key, title=title,
                    body=body, link=link, user_id=user_id, created_by=created_by,
                )
                recipients += 1
    return recipients


def notify_student_accounts(db, student_id, *, event_type, event_key, title, body,
                            link="", include_student=True, include_parent=False,
                            created_by=None):
    if not event_enabled(db, event_type):
        return 0
    types = []
    if include_student:
        types.append("student")
    if include_parent:
        types.append("parent")
    if not types:
        return 0
    placeholders = ",".join("?" for _ in types)
    rows = db.execute(
        f"""SELECT id FROM portal_accounts WHERE student_id = ? AND is_active = 1
            AND account_type IN ({placeholders})""",
        (student_id, *types),
    ).fetchall()
    for row in rows:
        _insert(
            db, event_type=event_type, event_key=event_key, title=title,
            body=body, link=link, portal_account_id=row["id"], created_by=created_by,
        )
    return len(rows)


def notify_online_test_result(db, student_id, *, quiz_id, title, score, max_score,
                              status, link=""):
    missed = status in ("missed", "expired")
    event_type = "online_test_missed" if missed else "online_test_result"
    body = (
        f"{title}: the student did not take the scheduled test."
        if missed
        else f"{title}: score {score} out of {max_score}."
    )
    return notify_student_accounts(
        db, student_id, event_type=event_type,
        event_key=f"online-test:{quiz_id}:student:{student_id}:{status}",
        title="Online test missed" if missed else "Online test result",
        body=body, link=link, include_student=not missed, include_parent=True,
    )


def notify_class_announcement(db, class_id, *, title, body, audience,
                              created_by, teacher_id=None):
    if audience not in ("students", "teachers", "both"):
        raise ValueError("Choose students, teachers, or both.")
    if teacher_id is not None and db.execute(
        "SELECT 1 FROM class_timetable WHERE class_id = ? AND teacher_id = ?",
        (class_id, teacher_id),
    ).fetchone() is None:
        raise ValueError("You can only notify a class assigned to you.")
    return notify_class(
        db, class_id, event_type="announcement",
        event_key=f"announcement:{uuid.uuid4().hex}", title=title, body=body,
        link="", include_students=audience in ("students", "both"),
        include_teachers=audience in ("teachers", "both"),
        created_by=created_by,
    )


def list_notifications(db, *, user_id=None, portal_account_id=None, portal_account_type=None,
                       limit=30):
    if (user_id is None) == (portal_account_id is None):
        raise ValueError("Specify exactly one notification recipient.")
    column, recipient = (
        ("recipient_user_id", user_id)
        if user_id is not None else ("recipient_portal_account_id", portal_account_id)
    )
    parent_filter = ""
    params = [recipient]
    if portal_account_id is not None and portal_account_type == "parent":
        placeholders = ",".join("?" for _ in PARENT_NOTIFICATION_EVENTS)
        parent_filter = f" AND event_type IN ({placeholders})"
        params.extend(PARENT_NOTIFICATION_EVENTS)
    params.append(limit)
    return db.execute(
        f"""SELECT * FROM in_app_notifications WHERE {column} = ? {parent_filter}
            ORDER BY created_at DESC, id DESC LIMIT ?""",
        params,
    ).fetchall()


def unread_count(db, *, user_id=None, portal_account_id=None, portal_account_type=None):
    if (user_id is None) == (portal_account_id is None):
        raise ValueError("Specify exactly one notification recipient.")
    column, recipient = (
        ("recipient_user_id", user_id)
        if user_id is not None else ("recipient_portal_account_id", portal_account_id)
    )
    parent_filter = ""
    params = [recipient]
    if portal_account_id is not None and portal_account_type == "parent":
        placeholders = ",".join("?" for _ in PARENT_NOTIFICATION_EVENTS)
        parent_filter = f" AND event_type IN ({placeholders})"
        params.extend(PARENT_NOTIFICATION_EVENTS)
    return db.execute(
        f"""SELECT COUNT(*) FROM in_app_notifications
            WHERE {column} = ? AND read_at IS NULL {parent_filter}""",
        params,
    ).fetchone()[0]


def recent_notifications(db, *, user_id=None, portal_account_id=None,
                         portal_account_type=None, limit=5):
    return list_notifications(
        db, user_id=user_id, portal_account_id=portal_account_id,
        portal_account_type=portal_account_type, limit=limit
    )


def mark_notification_read(db, notification_id, *, user_id=None, portal_account_id=None):
    if (user_id is None) == (portal_account_id is None):
        raise ValueError("Specify exactly one notification recipient.")
    column, recipient = (
        ("recipient_user_id", user_id)
        if user_id is not None else ("recipient_portal_account_id", portal_account_id)
    )
    return db.execute(
        f"""UPDATE in_app_notifications SET read_at = ?
            WHERE id = ? AND {column} = ? AND read_at IS NULL""",
        (utcnow(), notification_id, recipient),
    ).rowcount
