"""Short-lived, single-use local CAPTCHA challenges."""
import hashlib
import hmac
import secrets

from flask import current_app

from .db import get_db
from .utils import utc_in, utcnow


def issue_challenge():
    left = secrets.randbelow(8) + 2
    right = secrets.randbelow(left - 1) + 1
    token = secrets.token_urlsafe(24)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    answer_hash = hmac.new(
        current_app.config["SECRET_KEY"].encode("utf-8"),
        f"{token}:{left - right}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    db = get_db()
    now = utcnow()
    db.execute("DELETE FROM captcha_challenges WHERE expires_at < ? OR used_at IS NOT NULL", (now,))
    db.execute(
        """INSERT INTO captcha_challenges (token_hash, answer_hash, created_at, expires_at)
           VALUES (?, ?, ?, ?)""",
        (token_hash, answer_hash, now, utc_in(5)),
    )
    db.commit()
    return {"token": token, "question": f"{left} - {right} ="}


def verify_challenge(token, answer):
    if not token or len(token) > 100 or not answer or len(answer) > 3:
        return False
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    db = get_db()
    now = utcnow()
    row = db.execute(
        """SELECT answer_hash FROM captcha_challenges
           WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?""",
        (token_hash, now),
    ).fetchone()
    if row is None:
        return False
    changed = db.execute(
        """UPDATE captcha_challenges SET used_at = ?
           WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?""",
        (now, token_hash, now),
    ).rowcount
    db.commit()
    if not changed:
        return False
    answer = answer.strip()
    if len(answer) != 1 or answer not in "0123456789":
        return False
    expected = hmac.new(
        current_app.config["SECRET_KEY"].encode("utf-8"),
        f"{token}:{answer}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(row["answer_hash"], expected)
