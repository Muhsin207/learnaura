"""Notifications module: WhatsApp delivery and the notification log."""
from flask import Blueprint

bp = Blueprint("notifications", __name__, url_prefix="/notifications")

from . import routes  # noqa: E402,F401  (registers the routes on `bp`)
