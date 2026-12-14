import re
import sqlite3

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..profile_media import delete_profile_photo, save_profile_photo, send_profile_photo
from ..security import ROLES, hash_password, permission_required
from ..utils import normalize_phone, utcnow
from . import bp

_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@bp.route("/")
@permission_required("users.manage")
def index():
    rows = get_db().execute("SELECT * FROM users ORDER BY username").fetchall()
    return render_template("users/list.html", users=rows)


@bp.route("/new", methods=("GET", "POST"))
@permission_required("users.manage")
def create():
    form = {}
    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in
                ("username", "full_name", "role", "phone", "email")}
        form["username"] = form["username"].lower()
        password = request.form.get("password", "")
        errors = _validate_profile(form)
        if not _USERNAME_RE.match(form["username"]):
            errors.append("Username: 3-32 characters, letters, digits, dot, dash or underscore.")
        if form["role"] not in ROLES:
            errors.append("Select a valid role.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if not errors:
            db = get_db()
            photo_key = None
            try:
                photo_key = save_profile_photo(request.files.get("photo"))
                db.execute(
                    """INSERT INTO users
                       (username, full_name, password_hash, role, phone, email, photo_key, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (form["username"], form["full_name"], hash_password(password), form["role"],
                     form["phone"], form["email"], photo_key, utcnow()))
                db.commit()
                flash("User created.", "success")
                return redirect(url_for("users.index"))
            except sqlite3.IntegrityError:
                db.rollback()
                delete_profile_photo(photo_key)
                errors.append("That username is already taken.")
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
    return render_template("users/form.html", form=form, roles=ROLES, editing=False, user=None)


@bp.route("/<int:user_id>/edit", methods=("GET", "POST"))
@permission_required("users.manage")
def edit(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        abort(404)
    values = dict(user)
    if request.method == "POST":
        values["full_name"] = request.form.get("full_name", "").strip()
        values["phone"] = request.form.get("phone", "").strip()
        values["email"] = request.form.get("email", "").strip()
        errors = _validate_profile(values)
        old_photo = user["photo_key"]
        new_photo = None
        try:
            if not errors:
                new_photo = save_profile_photo(request.files.get("photo"))
                if new_photo is None:
                    new_photo = None if request.form.get("remove_photo") else old_photo
                db.execute(
                    """UPDATE users SET full_name = ?, phone = ?, email = ?, photo_key = ?
                       WHERE id = ?""",
                    (values["full_name"], values["phone"], values["email"], new_photo, user_id),
                )
                db.commit()
        except ValueError as exc:
            errors.append(str(exc))
        except Exception:
            db.rollback()
            delete_profile_photo(new_photo)
            raise
        if not errors:
            if old_photo != new_photo:
                delete_profile_photo(old_photo)
            flash("User profile updated.", "success")
            return redirect(url_for("users.index"))
        for error in errors:
            flash(error, "error")
        values["photo_key"] = old_photo
    return render_template("users/form.html", form=values, roles=ROLES, editing=True, user=user)


@bp.route("/<int:user_id>/toggle", methods=("POST",))
@permission_required("users.manage")
def toggle(user_id):
    if user_id == g.user["id"]:
        flash("You cannot deactivate your own account.", "error")
        return redirect(url_for("users.index"))
    db = get_db()
    changed = db.execute("UPDATE users SET is_active = 1 - is_active WHERE id = ?", (user_id,)).rowcount
    db.commit()
    if not changed:
        abort(404)
    return redirect(url_for("users.index"))


@bp.route("/<int:user_id>/photo")
@permission_required("users.manage")
def photo(user_id):
    user = get_db().execute("SELECT photo_key FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        abort(404)
    return send_profile_photo(user["photo_key"])


def _validate_profile(values):
    errors = []
    if not values.get("full_name") or len(values["full_name"]) > 100:
        errors.append("Full name is required (max 100 characters).")
    raw_phone = values.get("phone", "").strip()
    phone = normalize_phone(raw_phone, current_app.config["DEFAULT_COUNTRY_CODE"])
    if phone is None:
        errors.append("Enter a valid WhatsApp mobile number for password recovery.")
    else:
        values["phone"] = phone
    email = values.get("email", "").strip()
    if email and (len(email) > 254 or not _EMAIL_RE.fullmatch(email)):
        errors.append("Enter a valid email address.")
    else:
        values["email"] = email
    return errors
