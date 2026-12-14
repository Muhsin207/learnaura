"""Authentication, module-based permissions and CSRF protection."""
import functools
import secrets
from urllib.parse import urlparse

from flask import abort, g, redirect, request, session, url_for
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_db
from .utils import utc_in, utcnow

# --- Module-based access control ------------------------------------------------
# Each permission is "<module>.<action>". Roles are just named bundles of them,
# so adding a new module or role never requires touching the route code.
ALL_PERMISSIONS = frozenset({
    "users.manage",
    "students.view", "students.add", "students.manage",
    "study.manage", "marks.manage", "portal.manage",
    "attendance.view", "attendance.mark", "attendance.finalize",
    "notifications.view", "notifications.send",
    "notifications.in_app", "notifications.configure", "announcements.send",
    "feedback.manage", "feedback.responses", "complaints.view",
    "timetable.view", "timetable.manage",
})

ROLE_PERMISSIONS = {
    "admin": ALL_PERMISSIONS,
    "teacher": frozenset({
        "students.view", "students.add", "study.manage", "marks.manage",
        "attendance.view", "attendance.mark", "attendance.finalize", "feedback.manage",
        "timetable.view", "notifications.in_app", "announcements.send",
    }),
    "viewer": frozenset({"students.view", "attendance.view"}),
}
ROLES = tuple(ROLE_PERMISSIONS)

# Hash checked when the username does not exist, so login timing does not reveal
# which usernames are valid.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def has_permission(user, permission: str) -> bool:
    return bool(user) and permission in ROLE_PERMISSIONS.get(user["role"], frozenset())


def hash_password(password: str) -> str:
    return generate_password_hash(password)


MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15


def verify_login(username: str, password: str):
    """Return the user row if the credentials are valid and the account is usable.

    Brute-force protection: after MAX_FAILED_LOGINS consecutive failures the account is
    locked for LOCKOUT_MINUTES. The caller shows one generic message in every failure
    case, so neither unknown usernames nor locked accounts are revealed.
    """
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()
    if user is None:
        check_password_hash(_DUMMY_HASH, password)   # equalise timing with a real check
        return None

    password_ok = check_password_hash(user["password_hash"], password)
    locked = bool(user["locked_until"]) and user["locked_until"] > utcnow()
    if locked or not password_ok or not user["is_active"]:
        if not locked and not password_ok:
            db.execute(
                """UPDATE users SET failed_attempts = failed_attempts + 1,
                          locked_until = CASE WHEN failed_attempts + 1 >= ? THEN ? ELSE locked_until END
                   WHERE id = ?""", (MAX_FAILED_LOGINS, utc_in(LOCKOUT_MINUTES), user["id"]))
            db.commit()
        return None

    db.execute("UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?", (user["id"],))
    db.commit()
    return user


def safe_next_url(target):
    """Allow only same-site relative paths to prevent open-redirect attacks."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    parts = urlparse(target)
    return None if parts.scheme or parts.netloc else target


# --- Decorators -------------------------------------------------------------------
def _redirect_to_login():
    # Only GET pages can be returned to after login; a POST-only URL would answer 405.
    target = request.full_path.rstrip("?") if request.method == "GET" else None
    return redirect(url_for("auth.login", next=target))


def permission_required(permission: str):
    """Require login plus the given permission (403 if logged in without it)."""
    def decorator(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return _redirect_to_login()
            if not has_permission(g.user, permission):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return _redirect_to_login()
        return view(*args, **kwargs)
    return wrapped


# --- CSRF -----------------------------------------------------------------------
def csrf_token() -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def csrf_field() -> Markup:
    return Markup('<input type="hidden" name="csrf_token" value="%s">') % csrf_token()


def _enforce_csrf() -> None:
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf", "")
        if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            abort(400, description="Invalid or missing security token. Reload the page and retry.")


# --- Wiring -------------------------------------------------------------------------
def _load_user() -> None:
    g.login_transition = bool(session.pop("_login_transition", False))
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        user = get_db().execute(
            "SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,)
        ).fetchone()
        if user is None:
            session.clear()  # account removed or deactivated since login
        g.user = user


def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    # No third-party resources and no inline scripts: everything is served from this app.
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'self'")
    if (getattr(g, "user", None) is not None
            or getattr(g, "portal_account", None) is not None
            or request.blueprint == "portal"):
        response.headers["Cache-Control"] = "no-store"  # don't cache student data
    return response


def init_app(app) -> None:
    app.before_request(_load_user)
    app.before_request(_enforce_csrf)
    app.after_request(_security_headers)
    app.jinja_env.globals["csrf_field"] = csrf_field

    @app.context_processor
    def _template_helpers():
        user = g.get("user")
        portal_account = g.get("portal_account")
        unread_notifications = 0
        if user is not None and has_permission(user, "notifications.in_app"):
            from .notifications.in_app import unread_count
            unread_notifications = unread_count(get_db(), user_id=user["id"])
        elif portal_account is not None:
            from .notifications.in_app import unread_count
            unread_notifications = unread_count(
                get_db(), portal_account_id=portal_account["id"],
                portal_account_type=portal_account["account_type"],
            )
        return {
            "can": lambda permission: has_permission(user, permission),
            "unread_notifications": unread_notifications,
        }
