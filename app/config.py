"""Application configuration, read from environment variables.

Nothing secret lives in the source tree. See `.env.example` for the variables.
"""
import os
import secrets
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    # --- Core -------------------------------------------------------------
    # If SECRET_KEY is not set, a random key is generated per process. That is
    # fine for local development but logs everyone out on restart and breaks
    # multi-worker deployments, so set it explicitly in production.
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    SECRET_KEY_FROM_ENV = bool(os.environ.get("SECRET_KEY"))
    DATABASE = os.environ.get("DATABASE_PATH", str(BASE_DIR / "instance" / "attendance.sqlite3"))

    # --- Session cookie hardening -------------------------------------------
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Set SESSION_COOKIE_SECURE=1 when served over HTTPS.
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)
    SESSION_REFRESH_EACH_REQUEST = True
    STUDY_VIDEO_MAX_BYTES = int(
        os.environ.get("STUDY_VIDEO_MAX_BYTES", str(2 * 1024 * 1024 * 1024))
    )
    MAX_CONTENT_LENGTH = STUDY_VIDEO_MAX_BYTES + 12 * 1024 * 1024

    # --- Time -------------------------------------------------------------------
    # Timezone used to decide what "today" is when creating attendance sessions.
    TIMEZONE = os.environ.get("TIMEZONE", "Asia/Kolkata")

    # --- Phone numbers --------------------------------------------------------
    # Country code (digits only) assumed for guardian numbers entered without "+".
    DEFAULT_COUNTRY_CODE = os.environ.get("DEFAULT_COUNTRY_CODE", "91")

    # --- WhatsApp -------------------------------------------------------------
    # "click_to_chat" opens prefilled WhatsApp chats for staff to send manually.
    # "console" logs messages; "cloud_api" sends through Meta's Business API.
    WHATSAPP_PROVIDER = os.environ.get("WHATSAPP_PROVIDER", "click_to_chat")
    WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v27.0")
    # Business-initiated messages must use a pre-approved template. Leave empty
    # to send plain text (only delivered inside WhatsApp's 24-hour reply window).
    WHATSAPP_TEMPLATE_NAME = os.environ.get("WHATSAPP_TEMPLATE_NAME", "")
    WHATSAPP_TEMPLATE_LANG = os.environ.get("WHATSAPP_TEMPLATE_LANG", "en")
    WHATSAPP_BROADCAST_TEMPLATE_NAME = os.environ.get("WHATSAPP_BROADCAST_TEMPLATE_NAME", "")
    WHATSAPP_BROADCAST_TEMPLATE_LANG = os.environ.get("WHATSAPP_BROADCAST_TEMPLATE_LANG", "en")
    WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME = os.environ.get(
        "WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME", "")
    WHATSAPP_PORTAL_INVITE_TEMPLATE_LANG = os.environ.get(
        "WHATSAPP_PORTAL_INVITE_TEMPLATE_LANG", "en")
    WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME = os.environ.get(
        "WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME", "")
    WHATSAPP_TEACHER_DAILY_TEMPLATE_LANG = os.environ.get(
        "WHATSAPP_TEACHER_DAILY_TEMPLATE_LANG", "en")
    WHATSAPP_TIMEOUT_SECONDS = int(os.environ.get("WHATSAPP_TIMEOUT_SECONDS", "10"))
    # Max time a web request may spend sending messages. Anything left over stays
    # "pending" and is sent by "Retry" or `flask send-pending`, so a slow API can
    # never push the request past the web server's worker timeout.
    DISPATCH_TIME_BUDGET_SECONDS = float(os.environ.get("DISPATCH_TIME_BUDGET_SECONDS", "15"))
    PORTAL_BASE_URL = (
        os.environ.get("PORTAL_BASE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL", "")
    ).rstrip("/")
    PORTAL_INVITE_HOURS = int(os.environ.get("PORTAL_INVITE_HOURS", "24"))
    STUDY_DOCUMENT_MAX_BYTES = 10 * 1024 * 1024
    PROFILE_PHOTO_MAX_BYTES = 5 * 1024 * 1024
    PASSWORD_RESET_OTP_TEMPLATE_NAME = os.environ.get("WHATSAPP_PASSWORD_RESET_TEMPLATE_NAME", "")
    PASSWORD_RESET_OTP_TEMPLATE_LANG = os.environ.get("WHATSAPP_PASSWORD_RESET_TEMPLATE_LANG", "en")
    PASSWORD_RESET_OTP_MINUTES = int(os.environ.get("PASSWORD_RESET_OTP_MINUTES", "10"))

    # --- Reports --------------------------------------------------------------
    # Students whose attendance is below this percentage are highlighted in reports.
    LOW_ATTENDANCE_PERCENT = float(os.environ.get("LOW_ATTENDANCE_PERCENT", "75"))
