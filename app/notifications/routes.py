"""Notification log and manual retry of failed messages."""
from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..security import permission_required
from ..utils import to_int, utcnow
from . import bp
from . import in_app
from .service import (
    MAX_ATTEMPTS, MAX_BROADCAST_ATTEMPTS, MAX_BROADCAST_LENGTH, BroadcastError, describe_outcome,
    dispatch_broadcast, dispatch_pending, list_broadcasts, queue_class_broadcast,
)

STATUS_FILTERS = ("pending", "sending", "sent", "failed")


@bp.route("/in-app", methods=("GET", "POST"))
@permission_required("notifications.in_app")
def in_app_center():
    db = get_db()
    if request.method == "POST":
        class_id = to_int(request.form.get("class_id"))
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        audience = request.form.get("audience", "")
        errors = []
        if class_id is None or db.execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
            errors.append("Choose a valid class.")
        if not title or len(title) > 100:
            errors.append("Enter a notification title (max 100 characters).")
        if not body or len(body) > 1000:
            errors.append("Enter a message (max 1000 characters).")
        if audience not in ("students", "teachers", "both"):
            errors.append("Choose who should receive the notification.")
        if not errors:
            try:
                delivered = in_app.notify_class_announcement(
                    db, class_id, title=title, body=body, audience=audience,
                    created_by=g.user["id"],
                    teacher_id=g.user["id"] if g.user["role"] == "teacher" else None,
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                errors.append(str(exc))
            else:
                flash(f"Notification sent to {delivered} account(s).", "success")
                return redirect(url_for("notifications.in_app_center"))
        for error in errors:
            flash(error, "error")

    if g.user["role"] == "teacher":
        classes = db.execute(
            """SELECT DISTINCT c.id, c.name FROM classes c
               JOIN class_timetable t ON t.class_id = c.id
               WHERE t.teacher_id = ? ORDER BY c.name""",
            (g.user["id"],),
        ).fetchall()
    else:
        classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    rows = in_app.list_notifications(db, user_id=g.user["id"], limit=50)
    return render_template(
        "notifications/in_app.html", rows=rows, classes=classes,
        unread=in_app.unread_count(db, user_id=g.user["id"]),
        can_configure=g.user["role"] == "admin",
    )


@bp.route("/in-app/<int:notification_id>/read", methods=("POST",))
@permission_required("notifications.in_app")
def mark_in_app_read(notification_id):
    db = get_db()
    in_app.mark_notification_read(db, notification_id, user_id=g.user["id"])
    db.commit()
    return redirect(url_for("notifications.in_app_center"))


@bp.route("/preferences", methods=("GET", "POST"))
@permission_required("notifications.configure")
def preferences():
    db = get_db()
    if request.method == "POST":
        now = utcnow()
        for event_type in in_app.AUTOMATIC_EVENTS:
            enabled = 1 if request.form.get(event_type) == "1" else 0
            db.execute(
                """INSERT INTO notification_preferences
                   (event_type, enabled, updated_by, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(event_type) DO UPDATE SET
                     enabled = excluded.enabled, updated_by = excluded.updated_by,
                     updated_at = excluded.updated_at""",
                (event_type, enabled, g.user["id"], now),
            )
        db.commit()
        flash("Automatic notification settings saved.", "success")
        return redirect(url_for("notifications.preferences"))
    saved = {
        row["event_type"]: bool(row["enabled"])
        for row in db.execute("SELECT event_type, enabled FROM notification_preferences")
    }
    return render_template(
        "notifications/preferences.html", events=in_app.AUTOMATIC_EVENTS, saved=saved
    )


@bp.route("/")
@permission_required("notifications.view")
def index():
    status = request.args.get("status", "")
    sql = """SELECT n.*, st.name AS student_name, st.roll_no, c.name AS class_name,
                    s.session_date
             FROM notifications n
             JOIN students st ON st.id = n.student_id
             JOIN attendance_sessions s ON s.id = n.session_id
             JOIN classes c ON c.id = s.class_id"""
    params = []
    if status in STATUS_FILTERS:
        sql += " WHERE n.status = ?"
        params.append(status)
    sql += " ORDER BY n.id DESC LIMIT 200"
    rows = get_db().execute(sql, params).fetchall()
    return render_template("notifications/list.html", rows=rows, status=status,
                           statuses=STATUS_FILTERS, max_attempts=MAX_ATTEMPTS,
                           manual_mode=current_app.extensions["whatsapp_provider"] is None)


@bp.route("/retry", methods=("POST",))
@permission_required("notifications.send")
def retry_failed():
    provider = current_app.extensions["whatsapp_provider"]
    if provider is None:
        flash("Automatic retries are unavailable in click-to-chat mode. Open the finalized "
              "attendance sheet and send each WhatsApp message manually.", "warning")
        return redirect(url_for("notifications.index"))
    outcome = dispatch_pending(
        get_db(), provider, include_failed=True,
        time_budget=current_app.config["DISPATCH_TIME_BUDGET_SECONDS"])
    flash(describe_outcome("Retry finished", outcome),
          "success" if not (outcome["failed"] or outcome["deferred"]) else "warning")
    return redirect(url_for("notifications.index"))


@bp.route("/broadcasts", methods=("GET", "POST"))
@permission_required("notifications.send")
def broadcasts():
    db = get_db()
    provider = current_app.extensions["whatsapp_provider"]
    if request.method == "POST":
        if provider is None:
            flash("Class-wide messages require automatic WhatsApp delivery. Click-to-chat mode "
                  "only supports manual absence alerts.", "error")
        else:
            class_id = to_int(request.form.get("class_id"))
            message = request.form.get("message", "").strip()
            if not message or len(message) > MAX_BROADCAST_LENGTH:
                flash(f"Enter a message between 1 and {MAX_BROADCAST_LENGTH} characters.", "error")
            else:
                try:
                    broadcast_id = queue_class_broadcast(db, class_id, g.user["id"], message)
                    db.commit()
                except BroadcastError as exc:
                    db.rollback()
                    flash(str(exc), "error")
                else:
                    outcome = dispatch_broadcast(
                        db, provider, broadcast_id,
                        template_name=current_app.config["WHATSAPP_BROADCAST_TEMPLATE_NAME"],
                        template_lang=current_app.config["WHATSAPP_BROADCAST_TEMPLATE_LANG"],
                        time_budget=current_app.config["DISPATCH_TIME_BUDGET_SECONDS"])
                    flash(describe_outcome("Announcement delivery", outcome),
                          "success" if not (outcome["failed"] or outcome["deferred"]) else "warning")
                    return redirect(url_for("notifications.broadcast_detail", broadcast_id=broadcast_id))

    classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    return render_template("notifications/broadcasts.html", classes=classes,
                           broadcasts=list_broadcasts(db), max_length=MAX_BROADCAST_LENGTH,
                           manual_mode=provider is None)


@bp.route("/broadcasts/<int:broadcast_id>")
@permission_required("notifications.send")
def broadcast_detail(broadcast_id):
    db = get_db()
    broadcast = db.execute(
        """SELECT b.*, c.name AS class_name FROM whatsapp_broadcasts b
           JOIN classes c ON c.id = b.class_id WHERE b.id = ?""", (broadcast_id,)).fetchone()
    if broadcast is None:
        abort(404)
    recipients = db.execute(
        """SELECT r.*, s.name AS student_name, s.roll_no
           FROM whatsapp_broadcast_recipients r
           JOIN students s ON s.id = r.student_id
           WHERE r.broadcast_id = ? ORDER BY s.name, s.roll_no""", (broadcast_id,)).fetchall()
    retryable = db.execute(
        """SELECT COUNT(*) FROM whatsapp_broadcast_recipients
           WHERE broadcast_id = ? AND attempts < ? AND status IN ('pending', 'failed')""",
        (broadcast_id, MAX_BROADCAST_ATTEMPTS)).fetchone()[0]
    return render_template("notifications/broadcast_detail.html", broadcast=broadcast,
                           recipients=recipients, retryable=retryable,
                           manual_mode=current_app.extensions["whatsapp_provider"] is None)


@bp.route("/broadcasts/<int:broadcast_id>/retry", methods=("POST",))
@permission_required("notifications.send")
def retry_broadcast(broadcast_id):
    db = get_db()
    if db.execute("SELECT 1 FROM whatsapp_broadcasts WHERE id = ?", (broadcast_id,)).fetchone() is None:
        abort(404)
    provider = current_app.extensions["whatsapp_provider"]
    if provider is None:
        flash("Automatic retries are unavailable in click-to-chat mode.", "warning")
        return redirect(url_for("notifications.broadcast_detail", broadcast_id=broadcast_id))
    outcome = dispatch_broadcast(
        db, provider, broadcast_id,
        template_name=current_app.config["WHATSAPP_BROADCAST_TEMPLATE_NAME"],
        template_lang=current_app.config["WHATSAPP_BROADCAST_TEMPLATE_LANG"],
        include_failed=True,
        time_budget=current_app.config["DISPATCH_TIME_BUDGET_SECONDS"])
    flash(describe_outcome("Announcement retry", outcome),
          "success" if not (outcome["failed"] or outcome["deferred"]) else "warning")
    return redirect(url_for("notifications.broadcast_detail", broadcast_id=broadcast_id))
