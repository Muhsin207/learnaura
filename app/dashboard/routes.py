from flask import current_app, g, render_template

from ..attendance import service as attendance_service
from ..db import get_db
from ..notifications.in_app import recent_notifications, unread_count
from ..security import has_permission, login_required
from ..utils import local_now
from . import bp


@bp.route("/")
@login_required
def index():
    db = get_db()
    now = local_now(current_app.config["TIMEZONE"])
    today_date = now.date()
    today = today_date.isoformat()
    current_time = now.strftime("%H:%M")
    today_weekday = today_date.weekday()
    is_teacher = g.user["role"] == "teacher"
    is_admin = g.user["role"] == "admin"
    today_classes = (
        attendance_service.list_today_scheduled_classes(db, g.user["id"], today_date)
        if is_teacher else ()
    )
    current_classes = [
        scheduled_class for scheduled_class in today_classes
        if attendance_service.is_scheduled_now(
            db, g.user["id"], scheduled_class["class_id"], today_date, current_time)
    ]
    current_class_ids = {scheduled_class["class_id"] for scheduled_class in current_classes}
    schedule_end = db.execute(
        "SELECT MAX(end_time) FROM class_timetable WHERE weekday = ?",
        (today_weekday,),
    ).fetchone()[0] if is_admin else None
    day_schedule_over = bool(schedule_end and current_time >= schedule_end)
    if is_teacher:
        teacher_id = g.user["id"]
        stats = {
            "students": db.execute(
                """SELECT COUNT(*) FROM students
                   WHERE is_active = 1 AND class_id IN
                     (SELECT class_id FROM class_timetable WHERE teacher_id = ?)""",
                (teacher_id,),
            ).fetchone()[0],
            "classes": db.execute(
                "SELECT COUNT(DISTINCT class_id) FROM class_timetable WHERE teacher_id = ?",
                (teacher_id,),
            ).fetchone()[0],
            "open_sessions": db.execute(
                """SELECT COUNT(*) FROM attendance_sessions
                   WHERE status = 'open' AND session_date = ? AND class_id IN
                     (SELECT class_id FROM class_timetable
                      WHERE teacher_id = ? AND weekday = ?)""",
                (today, teacher_id, today_weekday),
            ).fetchone()[0],
            "today_sessions": db.execute(
                """SELECT COUNT(*) FROM attendance_sessions
                   WHERE session_date = ? AND class_id IN
                     (SELECT class_id FROM class_timetable
                      WHERE teacher_id = ? AND weekday = ?)""",
                (today, teacher_id, today_weekday),
            ).fetchone()[0],
            "failed_messages": None,
        }
    else:
        stats = {
            "students": db.execute("SELECT COUNT(*) FROM students WHERE is_active = 1").fetchone()[0],
            "classes": db.execute("SELECT COUNT(*) FROM classes").fetchone()[0],
            "open_sessions": db.execute(
                "SELECT COUNT(*) FROM attendance_sessions WHERE status = 'open'").fetchone()[0],
            "today_sessions": db.execute(
                "SELECT COUNT(*) FROM attendance_sessions WHERE session_date = ?", (today,)).fetchone()[0],
            "failed_messages": None,
        }
    if has_permission(g.user, "notifications.view"):
        stats["failed_messages"] = db.execute(
            "SELECT COUNT(*) FROM notifications WHERE status IN ('failed', 'pending')").fetchone()[0]
    video_scope = (
        "WHERE v.class_id IN (SELECT class_id FROM class_timetable WHERE teacher_id = ?)"
        if is_teacher else ""
    )
    video_params = (g.user["id"],) if is_teacher else ()
    video_stats = db.execute(
        f"""SELECT COUNT(DISTINCT v.id) AS lessons,
                  COUNT(DISTINCT CASE WHEN p.watched_seconds > 0
                    THEN CAST(v.id AS TEXT) || ':' || CAST(p.student_id AS TEXT) END) AS started,
                  COUNT(DISTINCT CASE WHEN p.completed_at IS NOT NULL
                    THEN CAST(v.id AS TEXT) || ':' || CAST(p.student_id AS TEXT) END) AS completed,
                  COALESCE(ROUND(AVG(CASE WHEN p.student_id IS NOT NULL
                    THEN MIN(100.0, p.furthest_seconds * 100.0 /
                                     (v.duration_minutes * 60)) END), 1), 0) AS average_progress
           FROM video_lessons v
           LEFT JOIN students st ON st.class_id = v.class_id AND st.is_active = 1
           LEFT JOIN video_progress p ON p.video_id = v.id AND p.student_id = st.id
           {video_scope}""",
        video_params,
    ).fetchone()
    class_scope = (
        "WHERE c.id IN (SELECT class_id FROM class_timetable WHERE teacher_id = ?)"
        if is_teacher else ""
    )
    class_params = (g.user["id"],) if is_teacher else ()
    class_overview = db.execute(
        f"""SELECT c.id, c.name,
                  (SELECT COUNT(*) FROM students st
                   WHERE st.class_id = c.id AND st.is_active = 1) AS student_count,
                  (SELECT COUNT(*) FROM video_lessons v
                   WHERE v.class_id = c.id) AS lesson_count
           FROM classes c {class_scope} ORDER BY c.name""",
        class_params,
    ).fetchall()
    attendance_scope = (
        """AND s.class_id IN (SELECT class_id FROM class_timetable
                              WHERE teacher_id = ? AND weekday = ?)"""
        if is_teacher else ""
    )
    attendance_params = (today, g.user["id"], today_weekday) if is_teacher else (today,)
    attendance_chart = db.execute(
        f"""SELECT
             COALESCE(SUM(CASE WHEN r.status IN ('present', 'late') THEN 1 ELSE 0 END), 0) AS attended,
             COALESCE(SUM(CASE WHEN r.status = 'absent' THEN 1 ELSE 0 END), 0) AS absent
           FROM attendance_sessions s JOIN attendance_records r ON r.session_id = s.id
           WHERE s.session_date = ? AND s.status = 'finalized' {attendance_scope}""",
        attendance_params,
    ).fetchone()
    chart_total = attendance_chart["attended"] + attendance_chart["absent"]
    attendance_chart = {
        "attended": attendance_chart["attended"],
        "absent": attendance_chart["absent"],
        "attended_percent": round(attendance_chart["attended"] * 100 / chart_total) if chart_total else 0,
        "absent_percent": round(attendance_chart["absent"] * 100 / chart_total) if chart_total else 0,
    }
    teachers = []
    if has_permission(g.user, "users.manage"):
        teachers = db.execute(
            """SELECT id, username, full_name, phone, email, photo_key
               FROM users WHERE role = 'teacher' AND is_active = 1 ORDER BY full_name"""
        ).fetchall()
        stats["open_complaints"] = db.execute(
            "SELECT COUNT(*) FROM student_complaints WHERE status != 'resolved'"
        ).fetchone()[0]
    today_scope = (
        """AND s.class_id IN (SELECT class_id FROM class_timetable
                              WHERE teacher_id = ? AND weekday = ?)"""
        if is_teacher else ""
    )
    today_params = (today, g.user["id"], today_weekday) if is_teacher else (today,)
    today_sessions = db.execute(
        f"""SELECT s.id, s.title, s.status, c.name AS class_name,
                  COALESCE(SUM(r.status = 'present'), 0) AS present_count,
                  COALESCE(SUM(r.status = 'late'), 0)    AS late_count,
                  COALESCE(SUM(r.status = 'absent'), 0)  AS absent_count
           FROM attendance_sessions s
           JOIN classes c ON c.id = s.class_id
           LEFT JOIN attendance_records r ON r.session_id = s.id
           WHERE s.session_date = ? {today_scope}
           GROUP BY s.id ORDER BY c.name, s.id""", today_params).fetchall()
    recent_staff_notifications = recent_notifications(db, user_id=g.user["id"])
    unread_staff_notifications = unread_count(db, user_id=g.user["id"])
    return render_template("dashboard.html", stats=stats, today=today,
                           today_sessions=today_sessions, attendance_chart=attendance_chart,
                           teachers=teachers, video_stats=video_stats,
                           class_overview=class_overview, is_teacher=is_teacher,
                           today_classes=today_classes, current_classes=current_classes,
                           current_class_ids=current_class_ids, current_time=current_time,
                           is_admin=is_admin, day_schedule_end=schedule_end,
                           day_schedule_over=day_schedule_over,
                           recent_notifications=recent_staff_notifications,
                           unread_notification_count=unread_staff_notifications)
