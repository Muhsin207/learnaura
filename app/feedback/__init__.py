"""Staff-authored feedback questions and admin-only response review."""
from flask import Blueprint

bp = Blueprint("feedback", __name__, url_prefix="/feedback")

from . import routes  # noqa: E402,F401
