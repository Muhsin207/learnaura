"""WhatsApp OTP password recovery for staff, student, and parent accounts."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from flask import abort, Blueprint, current_app, flash, redirect, render_template, request, session, url_for

from .db import get_db
from .notifications.whatsapp import Outgoing
from .security import hash_password
from .utils import normalize_phone, utc_in, utcnow

bp = Blueprint("password_reset", __name__, url_prefix="/password-reset")
_ACCOUNT_TYPES = {"staff", "student", "parent"}
_MAX_OTP_ATTEMPTS = 5
_MAX_REQUESTS_PER_HOUR = 3


@bp.route("/<account_type>", methods=("GET", "POST"))
def request_code(account_type):
    if account_type not in _ACCOUNT_TYPES:
        abort(404)
    form = {"username": "", "phone": ""}
    if request.method == "POST":
        form = {
            "username": request.form.get("username", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
        }
        error = _configuration_error()
        if error:
            flash(error, "error")
        else:
            phone = normalize_phone(form["phone"], current_app.config["DEFAULT_COUNTRY_CODE"])
            session["password_reset_challenge"] = secrets.token_urlsafe(24)
            if phone:
                _send_code(account_type, form["username"], phone,
                           session["password_reset_challenge"])
            flash("If those details match an active account, a WhatsApp code has been sent.", "success")
            return redirect(url_for("password_reset.verify_code", account_type=account_type))
    return render_template(
        "auth/forgot_password.html" if account_type == "staff" else "portal/forgot_password.html",
        account_type=account_type,
        form=form,
    )


@bp.route("/<account_type>/verify", methods=("GET", "POST"))
def verify_code(account_type):
    if account_type not in _ACCOUNT_TYPES:
        abort(404)
    if not session.get("password_reset_challenge"):
        flash("Request a new password-reset code.", "error")
        return redirect(url_for("password_reset.request_code", account_type=account_type))

    if request.method == "POST":
        password = request.form.get("new_password", "")
        confirmation = request.form.get("confirm_password", "")
        if len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
        elif password != confirmation:
            flash("Password confirmation does not match.", "error")
        elif not _complete_reset(
            account_type,
            session["password_reset_challenge"],
            request.form.get("otp", "").strip(),
            password,
        ):
            flash("That code is invalid, expired, or already used. Request a new code.", "error")
        else:
            session.pop("password_reset_challenge", None)
            session.clear()
            flash("Password reset. Sign in with your new password.", "success")
            if account_type == "staff":
                return redirect(url_for("auth.login"))
            return redirect(url_for(f"portal.{account_type}_login"))

    return render_template(
        "auth/reset_password.html" if account_type == "staff" else "portal/reset_password.html",
        account_type=account_type,
    )


def _configuration_error():
    config = current_app.config
    if config["WHATSAPP_PROVIDER"] != "cloud_api":
        return "WhatsApp password recovery is not configured. Contact the school administrator."
    if not config["WHATSAPP_TOKEN"] or not config["WHATSAPP_PHONE_NUMBER_ID"]:
        return "WhatsApp password recovery is not configured. Contact the school administrator."
    if not config["PASSWORD_RESET_OTP_TEMPLATE_NAME"]:
        return "WhatsApp password recovery is not configured. Contact the school administrator."
    if current_app.extensions["whatsapp_provider"].name != "cloud_api":
        return "WhatsApp password recovery is not configured. Contact the school administrator."
    if not 1 <= config["PASSWORD_RESET_OTP_MINUTES"] <= 30:
        return "Password-reset OTP duration must be between 1 and 30 minutes."
    return None


def _find_account(account_type, username, phone):
    db = get_db()
    if account_type == "staff":
        return db.execute(
            """SELECT id, phone FROM users
               WHERE username = ? AND phone = ? AND is_active = 1""",
            (username, phone),
        ).fetchone()
    phone_expression = ("COALESCE(NULLIF(s.phone, ''), s.guardian_phone)"
                        if account_type == "student" else "s.guardian_phone")
    return db.execute(
        f"""SELECT a.id, {phone_expression} AS phone
            FROM portal_accounts a JOIN students s ON s.id = a.student_id
            WHERE a.username = ? AND a.account_type = ? AND {phone_expression} = ?
              AND a.is_active = 1 AND s.is_active = 1""",
        (username, account_type, phone),
    ).fetchone()


def _send_code(account_type, username, phone, challenge):
    db = get_db()
    now = utcnow()
    if db.execute(
        "SELECT COUNT(*) FROM password_reset_otps WHERE phone = ? AND created_at >= ?",
        (phone, utc_in(-60)),
    ).fetchone()[0] >= _MAX_REQUESTS_PER_HOUR:
        return

    account = _find_account(account_type, username, phone)
    if account is None:
        return

    challenge_hash = hashlib.sha256(challenge.encode("ascii")).hexdigest()
    code = f"{secrets.randbelow(1_000_000):06d}"
    otp_hash = hmac.new(
        current_app.config["SECRET_KEY"].encode("utf-8"),
        f"password-reset:{challenge}:{code}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(
        minutes=current_app.config["PASSWORD_RESET_OTP_MINUTES"]
    )).isoformat(timespec="seconds")

    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE password_reset_otps SET consumed_at = ?
               WHERE account_type = ? AND account_id = ? AND consumed_at IS NULL""",
            (now, account_type, account["id"]),
        )
        db.execute(
            """INSERT INTO password_reset_otps
               (challenge_hash, account_type, account_id, phone, otp_hash, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (challenge_hash, account_type, account["id"], phone, otp_hash, now, expires_at),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    message = Outgoing(
        phone=phone,
        text=f"Your Learn Aura password-reset code is {code}. It expires in "
             f"{current_app.config['PASSWORD_RESET_OTP_MINUTES']} minutes.",
        template_params=(code,),
        template_name=current_app.config["PASSWORD_RESET_OTP_TEMPLATE_NAME"],
        template_lang=current_app.config["PASSWORD_RESET_OTP_TEMPLATE_LANG"],
    )
    try:
        result = current_app.extensions["whatsapp_provider"].send(message)
    except Exception as exc:
        result = None
        error = type(exc).__name__
        current_app.logger.error("WhatsApp password-reset delivery failed: %s", error)
    else:
        error = result.error if not result.ok else None
    if result is None or not result.ok:
        db.execute(
            """UPDATE password_reset_otps SET consumed_at = ?, send_error = ?
               WHERE challenge_hash = ?""",
            (utcnow(), (error or "WhatsApp delivery failed")[:200], challenge_hash),
        )
    else:
        db.execute(
            "UPDATE password_reset_otps SET sent_at = ? WHERE challenge_hash = ?",
            (utcnow(), challenge_hash),
        )
    db.commit()


def _complete_reset(account_type, challenge, code, new_password):
    if account_type not in _ACCOUNT_TYPES or not code.isdigit() or len(code) != 6:
        return False
    challenge_hash = hashlib.sha256(challenge.encode("ascii")).hexdigest()
    db = get_db()
    now = utcnow()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT * FROM password_reset_otps
               WHERE challenge_hash = ? AND account_type = ?""",
            (challenge_hash, account_type),
        ).fetchone()
        if (row is None or row["sent_at"] is None or row["consumed_at"] is not None
                or row["expires_at"] <= now or row["attempts"] >= _MAX_OTP_ATTEMPTS):
            db.rollback()
            return False
        expected = hmac.new(
            current_app.config["SECRET_KEY"].encode("utf-8"),
            f"password-reset:{challenge}:{code}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(row["otp_hash"], expected):
            db.execute(
                "UPDATE password_reset_otps SET attempts = attempts + 1 WHERE id = ?",
                (row["id"],),
            )
            db.commit()
            return False
        table = "users" if account_type == "staff" else "portal_accounts"
        changed = db.execute(
            f"""UPDATE {table} SET password_hash = ?, failed_attempts = 0, locked_until = NULL
                WHERE id = ? AND is_active = 1""",
            (hash_password(new_password), row["account_id"]),
        ).rowcount
        if not changed:
            db.rollback()
            return False
        db.execute(
            "UPDATE password_reset_otps SET consumed_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
