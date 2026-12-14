"""Staff-managed study documents and class assessments."""
from flask import Blueprint

bp = Blueprint("study", __name__, url_prefix="/study")

from . import routes  # noqa: E402,F401
