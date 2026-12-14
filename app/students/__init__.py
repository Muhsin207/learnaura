"""Students module: classes and student records (including guardian WhatsApp number)."""
from flask import Blueprint

bp = Blueprint("students", __name__, url_prefix="/students")

from . import routes  # noqa: E402,F401
