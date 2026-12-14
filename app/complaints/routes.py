from flask import abort, flash, redirect, render_template, request, url_for

from ..db import get_db
from ..security import permission_required
from ..utils import utcnow
from . import bp


@bp.route("/")
@permission_required("complaints.view")
def index():
    rows = get_db().execute(
        """SELECT c.*, s.name AS student_name, s.roll_no, cl.name AS class_name
           FROM student_complaints c
           JOIN students s ON s.id = c.student_id
           JOIN classes cl ON cl.id = s.class_id
           ORDER BY CASE c.status WHEN 'new' THEN 0 WHEN 'in_review' THEN 1 ELSE 2 END,
                    c.created_at DESC, c.id DESC"""
    ).fetchall()
    return render_template("complaints/index.html", complaints=rows)


@bp.route("/<int:complaint_id>/update", methods=("POST",))
@permission_required("complaints.view")
def update(complaint_id):
    status = request.form.get("status", "")
    note = request.form.get("admin_note", "").strip()
    if status not in {"new", "in_review", "resolved"} or len(note) > 2000:
        flash("Choose a valid status and keep the note under 2000 characters.", "error")
        return redirect(url_for("complaints.index"))
    db = get_db()
    changed = db.execute(
        """UPDATE student_complaints SET status = ?, admin_note = ?, updated_at = ?
           WHERE id = ?""",
        (status, note, utcnow(), complaint_id),
    ).rowcount
    db.commit()
    if not changed:
        abort(404)
    flash("Complaint updated.", "success")
    return redirect(url_for("complaints.index"))
