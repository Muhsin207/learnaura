import re
import sqlite3

from flask import Response, abort, current_app, flash, redirect, render_template, request, url_for

from ..db import get_db
from ..profile_media import delete_profile_photo, save_profile_photo, send_profile_photo
from ..security import permission_required
from ..utils import normalize_phone, to_int, utcnow
from . import bp
from .importer import SAMPLE_CSV, import_students


def _validate_student(form, db):
    """Return (clean_values, errors)."""
    errors = []
    class_id = to_int(form.get("class_id"))
    if class_id is None or db.execute("SELECT 1 FROM classes WHERE id = ?", (class_id,)).fetchone() is None:
        errors.append("Select a valid class.")
    roll_no = form.get("roll_no", "").strip()
    name = form.get("name", "").strip()
    guardian_name = form.get("guardian_name", "").strip()
    if not roll_no or len(roll_no) > 20:
        errors.append("Roll number is required (max 20 characters).")
    if not name or len(name) > 100:
        errors.append("Student name is required (max 100 characters).")
    if len(guardian_name) > 100:
        errors.append("Guardian name must be 100 characters or fewer.")
    phone = normalize_phone(form.get("guardian_phone"), current_app.config["DEFAULT_COUNTRY_CODE"])
    if phone is None:
        errors.append("Enter a valid guardian WhatsApp number (e.g. +919876543210).")
    raw_student_phone = form.get("phone", "").strip()
    student_phone = (normalize_phone(raw_student_phone, current_app.config["DEFAULT_COUNTRY_CODE"])
                     if raw_student_phone else None)
    if raw_student_phone and student_phone is None:
        errors.append("Enter a valid student mobile number, or leave it blank.")
    email = form.get("email", "").strip()
    if email and (len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
        errors.append("Enter a valid student email address.")
    return {"class_id": class_id, "roll_no": roll_no, "name": name,
            "guardian_name": guardian_name, "guardian_phone": phone,
            "phone": student_phone, "email": email}, errors


def _classes(db):
    return db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()


@bp.route("/")
@permission_required("students.view")
def index():
    db = get_db()
    class_id = to_int(request.args.get("class_id"))
    q = request.args.get("q", "").strip()
    sql = """SELECT st.*, c.name AS class_name FROM students st
             JOIN classes c ON c.id = st.class_id WHERE 1 = 1"""
    params = []
    if class_id is not None:
        sql += " AND st.class_id = ?"
        params.append(class_id)
    if q:
        sql += " AND (st.name LIKE ? OR st.roll_no LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    sql += " ORDER BY c.name, LENGTH(st.roll_no), st.roll_no"
    return render_template("students/list.html", students=db.execute(sql, params).fetchall(),
                           classes=_classes(db), class_id=class_id, q=q)


@bp.route("/new", methods=("GET", "POST"))
@permission_required("students.add")
def create():
    db = get_db()
    values = {}
    if request.method == "POST":
        values, errors = _validate_student(request.form, db)
        if not errors:
            photo_key = None
            try:
                photo_key = save_profile_photo(request.files.get("photo"))
                db.execute(
                    """INSERT INTO students (class_id, roll_no, name, guardian_name,
                                             guardian_phone, phone, email, photo_key, created_at)
                       VALUES (:class_id, :roll_no, :name, :guardian_name, :guardian_phone,
                               :phone, :email, :photo_key, :now)""",
                    {**values, "photo_key": photo_key, "now": utcnow()})
                db.commit()
                flash("Student added.", "success")
                return redirect(url_for("students.index"))
            except sqlite3.IntegrityError:
                db.rollback()
                delete_profile_photo(photo_key)
                errors.append("That roll number already exists in this class.")
            except ValueError as exc:
                db.rollback()
                delete_profile_photo(photo_key)
                errors.append(str(exc))
            except Exception:
                db.rollback()
                delete_profile_photo(photo_key)
                raise
        for error in errors:
            flash(error, "error")
        values = {**values, "guardian_phone": request.form.get("guardian_phone", ""),
                  "phone": request.form.get("phone", ""), "email": request.form.get("email", "")}
    return render_template("students/form.html", classes=_classes(db), student=values, editing=False)


@bp.route("/<int:student_id>/edit", methods=("GET", "POST"))
@permission_required("students.manage")
def edit(student_id):
    db = get_db()
    student = db.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    if student is None:
        abort(404)
    values = dict(student)
    if request.method == "POST":
        values, errors = _validate_student(request.form, db)
        old_photo = student["photo_key"]
        new_photo = None
        if not errors:
            try:
                new_photo = save_profile_photo(request.files.get("photo"))
                if new_photo is None:
                    new_photo = None if request.form.get("remove_photo") else old_photo
                db.execute(
                    """UPDATE students SET class_id = :class_id, roll_no = :roll_no, name = :name,
                              guardian_name = :guardian_name, guardian_phone = :guardian_phone,
                              phone = :phone, email = :email, photo_key = :photo_key
                       WHERE id = :id""",
                    {**values, "photo_key": new_photo, "id": student_id})
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                delete_profile_photo(new_photo)
                errors.append("That roll number already exists in this class.")
            except ValueError as exc:
                db.rollback()
                delete_profile_photo(new_photo)
                errors.append(str(exc))
            except Exception:
                db.rollback()
                delete_profile_photo(new_photo)
                raise
        if not errors:
            if old_photo != new_photo:
                delete_profile_photo(old_photo)
            flash("Student updated.", "success")
            return redirect(url_for("students.index"))
        for error in errors:
            flash(error, "error")
        values = {**values, "guardian_phone": request.form.get("guardian_phone", ""),
                  "phone": request.form.get("phone", ""), "email": request.form.get("email", ""),
                  "photo_key": old_photo}
    return render_template("students/form.html", classes=_classes(db), student=values, editing=True)


@bp.route("/<int:student_id>/toggle", methods=("POST",))
@permission_required("students.manage")
def toggle(student_id):
    """Deactivate/reactivate instead of deleting, so attendance history is preserved."""
    db = get_db()
    changed = db.execute(
        "UPDATE students SET is_active = 1 - is_active WHERE id = ?", (student_id,)).rowcount
    db.commit()
    if not changed:
        abort(404)
    return redirect(url_for("students.index"))


@bp.route("/<int:student_id>/photo")
@permission_required("students.view")
def photo(student_id):
    student = get_db().execute(
        "SELECT photo_key FROM students WHERE id = ?", (student_id,)
    ).fetchone()
    if student is None:
        abort(404)
    return send_profile_photo(student["photo_key"])


@bp.route("/classes", methods=("GET", "POST"))
@permission_required("students.manage")
def classes():
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name or len(name) > 50:
            flash("Class name is required (max 50 characters).", "error")
        else:
            try:
                db.execute("INSERT INTO classes (name) VALUES (?)", (name,))
                db.commit()
                flash("Class added.", "success")
            except sqlite3.IntegrityError:
                db.rollback()
                flash("That class already exists.", "error")
        return redirect(url_for("students.classes"))
    rows = db.execute(
        """SELECT c.id, c.name, COUNT(st.id) AS student_count FROM classes c
           LEFT JOIN students st ON st.class_id = c.id AND st.is_active = 1
           GROUP BY c.id ORDER BY c.name""").fetchall()
    return render_template("students/classes.html", classes=rows)


MAX_UPLOAD_BYTES = 1_000_000


@bp.route("/import", methods=("GET", "POST"))
@permission_required("students.manage")
def import_csv():
    """Bulk-add students from a CSV file (all-or-nothing, safe to re-upload)."""
    result = None
    if request.method == "POST":
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            flash("Choose a CSV file to upload.", "error")
        else:
            raw = upload.read(MAX_UPLOAD_BYTES + 1)
            if len(raw) > MAX_UPLOAD_BYTES:
                flash("That file is too large (limit 1 MB). Split it into smaller files.", "error")
            else:
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    flash("The file must be UTF-8 text. In Excel, save as 'CSV UTF-8'.", "error")
                else:
                    result = import_students(get_db(), text, current_app.config["DEFAULT_COUNTRY_CODE"])
                    if not result["error_count"]:
                        flash(f"Imported {result['created']} student(s), "
                              f"{result['classes_created']} new class(es), "
                              f"{result['skipped']} already existed.", "success")
                        return redirect(url_for("students.index"))
    return render_template("students/import.html", result=result)


@bp.route("/import/template.csv")
@permission_required("students.manage")
def import_template():
    return Response(SAMPLE_CSV, mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="students_template.csv"'})
