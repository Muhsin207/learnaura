"""Learn Aura - application factory."""
import logging
import os
import secrets
import time

from flask import Flask, render_template

from . import db, security
from .config import Config
from .notifications.whatsapp import build_provider


def _persistent_session_secret(instance_path: str) -> str:
    os.makedirs(instance_path, exist_ok=True)
    secret_path = os.path.join(instance_path, "session_secret.key")
    try:
        descriptor = os.open(secret_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        for _ in range(50):
            with open(secret_path, "r", encoding="ascii") as secret_file:
                secret = secret_file.read().strip()
            if len(secret) >= 64:
                return secret
            time.sleep(0.01)
        raise RuntimeError("The local session secret file is empty or incomplete.")

    secret = secrets.token_urlsafe(48)
    with os.fdopen(descriptor, "w", encoding="ascii") as secret_file:
        secret_file.write(secret)
        secret_file.flush()
        os.fsync(secret_file.fileno())
    return secret


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    if not app.config["SECRET_KEY_FROM_ENV"] and not app.config.get("TESTING"):
        app.config["SECRET_KEY"] = _persistent_session_secret(app.instance_path)

    # Python's default level (WARNING) would silently drop the console provider's
    # "message sent" lines. Child loggers (app.notifications...) inherit this level.
    app.logger.setLevel(logging.INFO)

    os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])), exist_ok=True)

    db.init_app(app)
    security.init_app(app)
    # Kept in `extensions` so tests (and future code) can swap in another provider.
    app.extensions["whatsapp_provider"] = build_provider(app.config)

    # Modules: each is a self-contained blueprint.
    from .attendance import bp as attendance_bp
    from .auth import bp as auth_bp
    from .complaints import bp as complaints_bp
    from .dashboard import bp as dashboard_bp
    from .feedback import bp as feedback_bp
    from .notifications import bp as notifications_bp
    from .password_reset import bp as password_reset_bp
    from .reports import bp as reports_bp
    from .students import bp as students_bp
    from .study import bp as study_bp
    from .timetable import bp as timetable_bp
    from .portal import bp as portal_bp
    from .users import bp as users_bp
    for blueprint in (auth_bp, dashboard_bp, students_bp, attendance_bp, reports_bp,
                      notifications_bp, study_bp, timetable_bp, portal_bp, users_bp,
                      password_reset_bp):
        app.register_blueprint(blueprint)
    for blueprint in (feedback_bp, complaints_bp):
        app.register_blueprint(blueprint)

    from .cli import register_commands
    register_commands(app)

    @app.get("/health")
    def health():
        """Liveness/readiness probe for load balancers and Docker: no login, no data."""
        try:
            db.get_db().execute("SELECT 1").fetchone()
        except Exception:  # noqa: BLE001 - any failure means "not healthy"
            return {"status": "error"}, 503
        return {"status": "ok"}

    for code in (400, 403, 404):
        app.register_error_handler(code, _render_error)
    return app


def _render_error(error):
    return render_template("error.html", error=error), error.code
