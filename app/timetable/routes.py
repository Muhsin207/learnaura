import re
import sqlite3

from flask import abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..notifications.in_app import notify_class
from ..security import permission_required
from ..utils import to_int, utcnow
from . import WEEKDAYS, bp

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


@bp.route("/")
@permission_required("timetable.view")
def index():
    db = get_db()
    teacher_view = g.user["role"] == "teacher"
    where = "WHERE t.teacher_id = ?" if teacher_view else ""
    params = (g.user["id"],) if teacher_view else ()
    entries = db.execute(
        f"""SELECT t.*, c.name AS class_name, u.full_name AS teacher_name
            FROM class_timetable t
            JOIN classes c ON c.id = t.class_id
            JOIN users u ON u.id = t.teacher_id
            {where}
            ORDER BY t.weekday, t.start_time, c.name, u.full_name""",
        params,
    ).fetchall()
    can_manage = g.user["role"] == "admin"
    classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall() if can_manage else ()
    teachers = db.execute(
        "SELECT id, full_name FROM users WHERE role = 'teacher' AND is_active = 1 ORDER BY full_name"
    ).fetchall() if can_manage else ()
    return render_template(
        "timetable/index.html", entries=entries, classes=classes, teachers=teachers,
        weekdays=WEEKDAYS, can_manage=can_manage,
    )


@bp.route("/new", methods=("POST",))
@permission_required("timetable.manage")
def create():
    db = get_db()
    class_id = to_int(request.form.get("class_id"))
    teacher_id = to_int(request.form.get("teacher_id"))
    weekday = to_int(request.form.get("weekday"))
    start_time = request.form.get("start_time", "").strip()
    end_time = request.form.get("end_time", "").strip()
    subject = request.form.get("subject", "").strip()
    room = request.form.get("room", "").strip()
    errors = []

    if class_id is None or db.execute(
        "SELECT 1 FROM classes WHERE id = ?", (class_id,)
    ).fetchone() is None:
        errors.append("Choose a valid class.")
    if teacher_id is None or db.execute(
        "SELECT 1 FROM users WHERE id = ? AND role = 'teacher' AND is_active = 1",
        (teacher_id,),
    ).fetchone() is None:
        errors.append("Choose an active teacher.")
    if weekday is None or not 0 <= weekday < len(WEEKDAYS):
        errors.append("Choose a valid day.")
    if not _TIME_RE.fullmatch(start_time) or not _TIME_RE.fullmatch(end_time) or start_time >= end_time:
        errors.append("Enter a valid start and end time; end time must be later.")
    if not subject or len(subject) > 80:
        errors.append("Subject is required and must be 80 characters or fewer.")
    if len(room) > 60:
        errors.append("Room must be 60 characters or fewer.")

    if not errors:
        class_conflict = db.execute(
            """SELECT 1 FROM class_timetable
               WHERE weekday = ? AND class_id = ?
                 AND start_time < ? AND end_time > ? LIMIT 1""",
            (weekday, class_id, end_time, start_time),
        ).fetchone()
        if class_conflict:
            errors.append("That class already has a timetable entry during this time.")

    if errors:
        for error in errors:
            flash(error, "error")
        return redirect(url_for("timetable.index"))

    teacher_conflicts = db.execute(
        """SELECT t.start_time, t.end_time, c.name AS class_name
           FROM class_timetable t JOIN classes c ON c.id = t.class_id
           WHERE t.weekday = ? AND t.teacher_id = ?
             AND t.start_time < ? AND t.end_time > ?
           ORDER BY t.start_time""",
        (weekday, teacher_id, end_time, start_time),
    ).fetchall()
    if teacher_conflicts and request.form.get("confirm_overlap") != "1":
        return render_template(
            "timetable/confirm_overlap.html",
            entry={
                "class_id": class_id, "teacher_id": teacher_id, "weekday": weekday,
                "start_time": start_time, "end_time": end_time,
                "subject": subject, "room": room,
            },
            teacher_conflicts=teacher_conflicts,
            weekday_name=WEEKDAYS[weekday],
        )

    try:
        entry_id = db.execute(
            """INSERT INTO class_timetable
               (class_id, teacher_id, weekday, start_time, end_time, subject, room, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (class_id, teacher_id, weekday, start_time, end_time, subject, room, utcnow()),
        ).lastrowid
        notify_class(
            db, class_id, event_type="timetable_changed",
            event_key=f"timetable:{entry_id}:created",
            title="This week's timetable changed",
            body=f"{WEEKDAYS[weekday]} {start_time}–{end_time}: {subject} for "
                 f"{db.execute('SELECT name FROM classes WHERE id = ?', (class_id,)).fetchone()['name']}. "
                 "Please check the updated timetable.",
            link="/timetable/", include_students=True, include_teachers=True,
            created_by=g.user["id"],
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        flash("The timetable entry could not be saved. Check the selected class and teacher.", "error")
        return redirect(url_for("timetable.index"))

    flash("Timetable entry added.", "success")
    return redirect(url_for("timetable.index"))


@bp.route("/<int:entry_id>/delete", methods=("POST",))
@permission_required("timetable.manage")
def delete(entry_id):
    db = get_db()
    entry = db.execute(
        """SELECT t.class_id, t.teacher_id, t.weekday, t.start_time, t.end_time,
                  t.subject, c.name AS class_name
           FROM class_timetable t JOIN classes c ON c.id = t.class_id
           WHERE t.id = ?""",
        (entry_id,),
    ).fetchone()
    if entry is None:
        abort(404)
    changed = db.execute("DELETE FROM class_timetable WHERE id = ?", (entry_id,)).rowcount
    if changed:
        notify_class(
            db, entry["class_id"], event_type="timetable_changed",
            event_key=f"timetable:{entry_id}:deleted",
            title="This week's timetable changed",
            body=f"{WEEKDAYS[entry['weekday']]} {entry['start_time']}–{entry['end_time']}: "
                 f"{entry['subject']} for {entry['class_name']} was removed. "
                 "Please check the updated timetable.",
            link="/timetable/", include_students=True, include_teachers=True,
            extra_user_ids=(entry["teacher_id"],), created_by=g.user["id"],
        )
    db.commit()
    if not changed:
        abort(404)
    flash("Timetable entry removed.", "success")
    return redirect(url_for("timetable.index"))
