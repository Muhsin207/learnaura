"""Admin-managed class schedules and teacher timetable views."""
from flask import Blueprint

bp = Blueprint("timetable", __name__, url_prefix="/timetable")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

from . import routes  # noqa: E402,F401
