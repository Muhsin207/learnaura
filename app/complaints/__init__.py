"""Admin-only review of student portal complaints."""
from flask import Blueprint

bp = Blueprint("complaints", __name__, url_prefix="/complaints")

from . import routes  # noqa: E402,F401
