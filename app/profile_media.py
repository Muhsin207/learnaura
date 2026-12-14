"""Private profile photo storage and delivery."""
import re
import uuid
from pathlib import Path

from flask import abort, current_app, send_file


_PHOTO_TYPES = (
    (".jpg", "image/jpeg", lambda raw: raw.startswith(b"\xff\xd8\xff")),
    (".png", "image/png", lambda raw: raw.startswith(b"\x89PNG\r\n\x1a\n")),
    (".webp", "image/webp", lambda raw: len(raw) >= 12 and raw[:4] == b"RIFF"
     and raw[8:12] == b"WEBP"),
)
_KEY_RE = re.compile(r"^[0-9a-f]{32}\.(jpg|png|webp)$")


def save_profile_photo(upload):
    if upload is None or not upload.filename:
        return None
    raw = upload.read(current_app.config["PROFILE_PHOTO_MAX_BYTES"] + 1)
    if len(raw) > current_app.config["PROFILE_PHOTO_MAX_BYTES"]:
        raise ValueError("Photo must be 5 MB or smaller.")
    if not raw:
        raise ValueError("The selected photo is empty.")
    photo_type = next((item for item in _PHOTO_TYPES if item[2](raw)), None)
    if photo_type is None:
        raise ValueError("Upload a valid JPG, PNG, or WebP image.")

    extension, _content_type, _check = photo_type
    key = f"{uuid.uuid4().hex}{extension}"
    directory = Path(current_app.config["DATABASE"]).parent / "profile_photos"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / key).write_bytes(raw)
    return key


def delete_profile_photo(key):
    if not key or not _KEY_RE.fullmatch(key):
        return
    path = Path(current_app.config["DATABASE"]).parent / "profile_photos" / key
    if path.is_file():
        path.unlink()


def send_profile_photo(key):
    if not key or not _KEY_RE.fullmatch(key):
        abort(404)
    path = Path(current_app.config["DATABASE"]).parent / "profile_photos" / key
    if not path.is_file():
        abort(404)
    content_type = next(item[1] for item in _PHOTO_TYPES if key.endswith(item[0]))
    return send_file(path, mimetype=content_type, conditional=True)
