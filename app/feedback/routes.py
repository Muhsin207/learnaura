from flask import abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..security import permission_required
from ..utils import to_int, utcnow
from . import bp


@bp.route("/", methods=("GET", "POST"))
@permission_required("feedback.manage")
def index():
    db = get_db()
    classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    if request.method == "POST":
        question = request.form.get("question", "").strip()
        raw_class_id = request.form.get("class_id", "").strip()
        class_id = to_int(raw_class_id) if raw_class_id else None
        errors = []
        if not question or len(question) > 500:
            errors.append("Enter a question of 1 to 500 characters.")
        if raw_class_id and (class_id is None or not db.execute(
                "SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone()):
            errors.append("Select a valid class, or choose all classes.")
        if errors:
            for error in errors:
                flash(error, "error")
        else:
            db.execute(
                """INSERT INTO feedback_questions (class_id, question, created_by, created_at)
                   VALUES (?, ?, ?, ?)""",
                (class_id, question, g.user["id"], utcnow()),
            )
            db.commit()
            flash("Feedback question created for students.", "success")
            return redirect(url_for("feedback.index"))

    if g.user["role"] == "admin":
        questions = db.execute(
            """SELECT q.id, q.question, q.class_id, q.created_by, q.created_at, q.closes_at, q.is_active,
                      c.name AS class_name, u.full_name AS author,
                      COUNT(r.id) AS response_count
               FROM feedback_questions q
               LEFT JOIN classes c ON c.id = q.class_id
               JOIN users u ON u.id = q.created_by
               LEFT JOIN feedback_responses r ON r.question_id = q.id
               GROUP BY q.id ORDER BY q.created_at DESC, q.id DESC"""
        ).fetchall()
    else:
        questions = db.execute(
            """SELECT q.id, q.question, q.class_id, q.created_by, q.created_at, q.closes_at, q.is_active,
                      c.name AS class_name, u.full_name AS author, NULL AS response_count
               FROM feedback_questions q
               LEFT JOIN classes c ON c.id = q.class_id
               JOIN users u ON u.id = q.created_by
               WHERE q.created_by = ? ORDER BY q.created_at DESC, q.id DESC""",
            (g.user["id"],),
        ).fetchall()
    return render_template("feedback/index.html", classes=classes, questions=questions)


@bp.route("/<int:question_id>/responses")
@permission_required("feedback.responses")
def responses(question_id):
    db = get_db()
    question = db.execute(
        """SELECT q.question, q.created_at, c.name AS class_name
           FROM feedback_questions q LEFT JOIN classes c ON c.id = q.class_id
           WHERE q.id = ?""",
        (question_id,),
    ).fetchone()
    if question is None:
        abort(404)
    rows = db.execute(
        """SELECT r.response, r.created_at, r.updated_at, s.name AS student_name, s.roll_no,
                  c.name AS student_class
           FROM feedback_responses r JOIN students s ON s.id = r.student_id
           JOIN classes c ON c.id = s.class_id
           WHERE r.question_id = ? ORDER BY c.name, LENGTH(s.roll_no), s.roll_no""",
        (question_id,),
    ).fetchall()
    return render_template("feedback/responses.html", question=question, responses=rows)


@bp.route("/<int:question_id>/close", methods=("POST",))
@permission_required("feedback.manage")
def close(question_id):
    db = get_db()
    question = db.execute(
        "SELECT created_by FROM feedback_questions WHERE id = ?", (question_id,)
    ).fetchone()
    if question is None:
        abort(404)
    if g.user["role"] != "admin" and question["created_by"] != g.user["id"]:
        abort(403)
    db.execute("UPDATE feedback_questions SET is_active = 0 WHERE id = ?", (question_id,))
    db.commit()
    flash("Feedback question closed.", "success")
    return redirect(url_for("feedback.index"))
