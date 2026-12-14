"""Attendance routes. Thin: validation and rules live in `service.py`."""
from urllib.parse import urlencode
from time import monotonic

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..notifications.in_app import notify_student_accounts
from ..notifications.service import (
    build_message, describe_outcome, dispatch_pending, dispatch_teacher_daily_report,
    get_absence_recipients, queue_teacher_daily_report,
)
from ..security import permission_required
from ..utils import is_valid_e164, local_now, local_today, to_int
from . import bp, service


@bp.route("/")
@permission_required("attendance.view")
def index():
    db = get_db()
    teacher_view = g.user["role"] == "teacher"
    now = local_now(current_app.config["TIMEZONE"])
    today = now.date()
    current_time = now.strftime("%H:%M")
    today_classes = (
        service.list_today_scheduled_classes(db, g.user["id"], today)
        if teacher_view else ()
    )
    current_class_ids = {
        row["class_id"] for row in today_classes
        if service.is_scheduled_now(db, g.user["id"], row["class_id"], today, current_time)
    }
    return render_template(
        "attendance/sessions.html",
        sessions=() if teacher_view else service.list_sessions(db),
        today_classes=today_classes,
        today=today.isoformat(),
        current_time=current_time,
        current_class_ids=current_class_ids,
        teacher_view=teacher_view,
    )


@bp.route("/new", methods=("GET", "POST"))
@permission_required("attendance.mark")
def new_session():
    db = get_db()
    if g.user["role"] != "admin":
        abort(403)
    today = local_today(current_app.config["TIMEZONE"])
    teacher_view = False
    classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    selected_class_id = to_int(request.args.get("class_id"))
    if selected_class_id not in {row["id"] for row in classes}:
        selected_class_id = None
    if request.method == "POST":
        class_id = to_int(request.form.get("class_id"))
        try:
            session_id = service.create_session(
                db, class_id, request.form.get("session_date"),
                request.form.get("title"), g.user["id"], today=today)
        except service.AttendanceError as exc:
            flash(str(exc), "error")
        else:
            return redirect(url_for("attendance.mark", session_id=session_id))
    return render_template(
        "attendance/new.html", classes=classes, today=today.isoformat(),
        teacher_view=teacher_view, selected_class_id=selected_class_id,
    )


@bp.route("/today/<int:class_id>/take", methods=("POST",))
@permission_required("attendance.mark")
def take_today(class_id):
    db = get_db()
    now = local_now(current_app.config["TIMEZONE"])
    today = now.date()
    current_time = now.strftime("%H:%M")
    if (g.user["role"] != "teacher"
            or not service.is_scheduled_now(
                db, g.user["id"], class_id, today, current_time)):
        abort(403)

    attendance_session = db.execute(
        """SELECT id FROM attendance_sessions
           WHERE class_id = ? AND session_date = ?
           ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC
           LIMIT 1""",
        (class_id, today.isoformat()),
    ).fetchone()
    if attendance_session is not None:
        return redirect(url_for("attendance.mark", session_id=attendance_session["id"]))

    try:
        session_id = service.create_session(
            db, class_id, today.isoformat(), "Full day", g.user["id"], today=today)
    except service.AttendanceError as exc:
        flash(str(exc), "error")
        return redirect(url_for("attendance.index"))
    return redirect(url_for("attendance.mark", session_id=session_id))


def _require_teacher_today_class(db, attendance_session):
    if g.user["role"] != "teacher":
        return
    now = local_now(current_app.config["TIMEZONE"])
    today = now.date()
    if (attendance_session["session_date"] != today.isoformat()
            or not service.is_scheduled_today(
                db, g.user["id"], attendance_session["class_id"], today)):
        abort(403)
    if (attendance_session["status"] == "open"
            and not service.is_scheduled_now(
                db, g.user["id"], attendance_session["class_id"],
                today, now.strftime("%H:%M"))):
        abort(403)


@bp.route("/<int:session_id>")
@permission_required("attendance.view")
def mark(session_id):
    db = get_db()
    session = service.get_session(db, session_id)
    if session is None:
        abort(404)
    _require_teacher_today_class(db, session)
    whatsapp_links = []
    if (session["status"] == "finalized"
            and current_app.config["WHATSAPP_PROVIDER"] == "click_to_chat"):
        for row in get_absence_recipients(db, session_id):
            message = build_message(
                row["guardian_name"], row["student_name"], row["class_name"],
                row["session_date"], row["title"])
            link = None
            if is_valid_e164(row["guardian_phone"]):
                phone = row["guardian_phone"].lstrip("+")
                link = f"https://wa.me/{phone}?{urlencode({'text': message})}"
            whatsapp_links.append({**dict(row), "whatsapp_link": link})
    return render_template("attendance/mark.html", session=session,
                           roster=service.get_roster(db, session_id),
                           whatsapp_links=whatsapp_links)


@bp.route("/<int:session_id>/save", methods=("POST",))
@permission_required("attendance.mark")
def save(session_id):
    db = get_db()
    attendance_session = service.get_session(db, session_id)
    if attendance_session is not None:
        _require_teacher_today_class(db, attendance_session)
    try:
        count = service.save_marks(db, session_id, service.parse_marks(request.form),
                                   g.user["id"])
        flash(f"Saved {count} mark(s).", "success")
    except service.AttendanceError as exc:
        flash(str(exc), "error")
    return redirect(url_for("attendance.mark", session_id=session_id))


@bp.route("/<int:session_id>/finalize", methods=("POST",))
@permission_required("attendance.finalize")
def finalize(session_id):
    db = get_db()
    attendance_session = service.get_session(db, session_id)
    if attendance_session is not None:
        _require_teacher_today_class(db, attendance_session)
    manual_whatsapp = current_app.config["WHATSAPP_PROVIDER"] == "click_to_chat"
    try:
        summary = service.finalize_session(db, session_id, g.user["id"],
                                           service.parse_marks(request.form),
                                           queue_notifications=not manual_whatsapp)
    except service.AttendanceError as exc:
        flash(str(exc), "error")
        return redirect(url_for("attendance.mark", session_id=session_id))

    for row in get_absence_recipients(db, session_id):
        notify_student_accounts(
            db, row["student_id"], event_type="attendance_absent",
            event_key=f"attendance-absent:{session_id}:student:{row['student_id']}",
            title="Attendance update",
            body=f"{row['student_name']} was marked absent in {row['class_name']} "
                 f"on {row['session_date']}.",
            link="/portal/", include_student=False, include_parent=True,
            created_by=g.user["id"],
        )
    db.commit()

    if manual_whatsapp:
        recipient_count = len(get_absence_recipients(db, session_id))
        if recipient_count:
            flash(
                f"Session finalized. Open WhatsApp for each of the {recipient_count} absent "
                "students and tap Send; messages have not been sent yet.",
                "success",
            )
        else:
            flash("Session finalized. There are no absent students to notify.", "success")
        return redirect(url_for("attendance.mark", session_id=session_id))

    # Attendance is committed. Now notify guardians; failures here never undo it.
    outcome = dispatch_pending(
        db, current_app.extensions["whatsapp_provider"], session_id=session_id,
        time_budget=current_app.config["DISPATCH_TIME_BUDGET_SECONDS"])
    flash(describe_outcome(
        f"Session finalized, {summary['auto_marked']} unmarked student(s) set to absent. WhatsApp",
        outcome), "success" if not (outcome["failed"] or outcome["deferred"]) else "warning")
    return redirect(url_for("attendance.mark", session_id=session_id))


@bp.route("/day/finalize", methods=("POST",))
@permission_required("attendance.finalize")
def finalize_day():
    if g.user["role"] != "admin":
        abort(403)
    if (current_app.config["WHATSAPP_PROVIDER"] != "cloud_api"
            or not current_app.config["WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME"]):
        flash(
            "End-of-day teacher reports require WhatsApp Cloud API and an approved daily-summary template.",
            "error",
        )
        return redirect(url_for("dashboard.index"))

    db = get_db()
    now = local_now(current_app.config["TIMEZONE"])
    today = now.date()
    schedule_end = db.execute(
        "SELECT MAX(end_time) FROM class_timetable WHERE weekday = ?",
        (today.weekday(),),
    ).fetchone()[0]
    if not schedule_end:
        flash("There are no timetable classes scheduled for today.", "error")
        return redirect(url_for("dashboard.index"))
    if now.strftime("%H:%M") < schedule_end:
        flash(f"Finalize the day after the last scheduled class ends at {schedule_end}.", "error")
        return redirect(url_for("dashboard.index"))

    all_today_sessions = db.execute(
        "SELECT id, status FROM attendance_sessions WHERE session_date = ? ORDER BY id",
        (today.isoformat(),),
    ).fetchall()
    open_sessions = [row["id"] for row in all_today_sessions if row["status"] == "open"]
    for session_id in open_sessions:
        service.finalize_session(db, session_id, g.user["id"], queue_notifications=True)

    provider = current_app.extensions["whatsapp_provider"]
    started = monotonic()
    time_budget = current_app.config["DISPATCH_TIME_BUDGET_SECONDS"]
    parent_outcome = {"sent": 0, "failed": 0, "deferred": 0}
    for row in all_today_sessions:
        remaining = max(0, time_budget - (monotonic() - started))
        outcome = dispatch_pending(
            db, provider, session_id=row["id"], time_budget=remaining)
        for key in parent_outcome:
            parent_outcome[key] += outcome[key]

    report_id = queue_teacher_daily_report(db, today, g.user["id"])
    remaining = max(0, time_budget - (monotonic() - started))
    teacher_outcome = dispatch_teacher_daily_report(
        db, provider, report_id,
        current_app.config["WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME"],
        current_app.config["WHATSAPP_TEACHER_DAILY_TEMPLATE_LANG"],
        include_failed=True,
        time_budget=remaining,
    )
    report_status = db.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(status = 'sent'), 0) AS sent,
                  COALESCE(SUM(status = 'failed'), 0) AS failed,
                  COALESCE(SUM(status IN ('pending', 'sending')), 0) AS pending
           FROM teacher_daily_report_recipients WHERE report_id = ?""",
        (report_id,),
    ).fetchone()
    if not report_status["total"]:
        flash("Today's sheets were finalized, but no teachers are scheduled to receive a summary.", "warning")
        return redirect(url_for("dashboard.index"))

    summary = (
        f"Finalized {len(open_sessions)} open session(s). Teacher summaries: "
        f"{report_status['sent']} sent, {report_status['failed']} failed, "
        f"{report_status['pending']} pending. Parent alerts: {parent_outcome['sent']} sent, "
        f"{parent_outcome['failed']} failed, {parent_outcome['deferred']} pending."
    )
    warning = bool(
        report_status["failed"] or report_status["pending"]
        or teacher_outcome["deferred"] or parent_outcome["failed"]
        or parent_outcome["deferred"]
    )
    flash(summary, "warning" if warning else "success")
    return redirect(url_for("dashboard.index"))
