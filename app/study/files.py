from pathlib import Path

from flask import abort, current_app, send_file


def storage_path(storage_key: str) -> Path:
    return Path(current_app.config["DATABASE"]).parent / "study_documents" / storage_key


def video_storage_path(storage_key: str) -> Path:
    return Path(current_app.config["DATABASE"]).parent / "study_videos" / storage_key


def send_document(document):
    path = storage_path(document["storage_key"])
    if not path.is_file():
        abort(404)
    return send_file(
        path,
        mimetype=document["content_type"],
        as_attachment=True,
        download_name=document["original_filename"],
    )
