from flask import flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from ..captcha import issue_challenge, verify_challenge
from ..db import get_db
from ..security import hash_password, login_required, safe_next_url, verify_login
from . import bp


@bp.route("/login", methods=("GET", "POST"))
def login():
    if g.user is not None:
        return redirect(url_for("dashboard.index"))
    next_url = request.values.get("next", "")
    if request.method == "POST":
        if not verify_challenge(request.form.get("captcha_token"), request.form.get("captcha_answer")):
            flash("Solve the security question and try again.", "error")
        else:
            user = verify_login(request.form.get("username", ""), request.form.get("password", ""))
            if user is None:
                # One generic message: don't reveal whether the username exists.
                flash("Invalid username or password.", "error")
            else:
                session.clear()                 # new session id on login (prevents fixation)
                session["user_id"] = user["id"]
                session["_login_transition"] = True
                session.permanent = True
                return redirect(safe_next_url(next_url) or url_for("dashboard.index"))
    return render_template("auth/login.html", next_url=next_url, captcha=issue_challenge())


@bp.route("/logout", methods=("POST",))
@login_required
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=("GET", "POST"))
@login_required
def change_password():
    """Any signed-in user can change their own password (no admin or CLI needed)."""
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not check_password_hash(g.user["password_hash"], current):
            flash("Your current password is not correct.", "error")
        elif len(new) < 8:
            flash("The new password must be at least 8 characters.", "error")
        elif new != confirm:
            flash("The new password and its confirmation do not match.", "error")
        elif new == current:
            flash("Choose a password different from the current one.", "error")
        else:
            db = get_db()
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                       (hash_password(new), g.user["id"]))
            db.commit()
            flash("Password changed.", "success")
            return redirect(url_for("dashboard.index"))
    return render_template("auth/password.html")
