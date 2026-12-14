"""Small, dependency-free helpers shared across modules."""
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def utcnow() -> str:
    """Current UTC time as an ISO-8601 string (lexicographically sortable)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_in(minutes: int) -> str:
    """UTC timestamp `minutes` from now, in the same format as `utcnow()`."""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def local_today(tz_name: str) -> date:
    """Today's date in the school's timezone (the server clock may be in another zone).

    Falls back to UTC if the zone name is unknown or tz data is not installed.
    """
    return local_now(tz_name).date()


def local_now(tz_name: str) -> datetime:
    """Current aware datetime in the school's timezone."""
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    return datetime.now(tz)


def to_int(value, default=None):
    """Parse an int from form input; return `default` instead of raising."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_valid_e164(phone: str) -> bool:
    return bool(phone) and bool(_E164_RE.match(phone))


def normalize_phone(raw, default_country_code: str = "91"):
    """Normalise a phone number to E.164 (`+<country><number>`), or return None.

    Rules:
      * spaces, dashes, dots and brackets are removed;
      * a leading "00" is treated as "+";
      * with no "+", a number that already starts with the default country code
        and is longer than 10 digits is assumed to include it; otherwise leading
        zeros (trunk prefix) are dropped and the default country code is added.

    The no-"+" heuristic assumes 10-digit national numbers (true for India).
    Ask users to enter "+<country code>" if you serve other countries.
    """
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-().]", "", str(raw))
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        candidate = cleaned
    else:
        if not cleaned.isdigit():
            return None
        if cleaned.startswith(default_country_code) and len(cleaned) > 10:
            candidate = "+" + cleaned
        else:
            candidate = "+" + default_country_code + cleaned.lstrip("0")
    return candidate if is_valid_e164(candidate) else None


def csv_safe(value) -> str:
    """Neutralise spreadsheet formula injection in exported CSV cells.

    Excel / Sheets treat cells starting with = + - @ as formulas. Names come from
    users, so prefix such cells with an apostrophe before exporting.
    """
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
