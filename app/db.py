"""SQLite connection handling (one connection per request)."""
import sqlite3

from flask import current_app, g


def get_db() -> sqlite3.Connection:
    """Return the request-scoped connection, creating it on first use."""
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"])
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores FKs unless enabled
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db() -> None:
    """Create tables if they do not exist yet."""
    conn = get_db()
    conn.execute("PRAGMA journal_mode = WAL")  # readers no longer block the single writer
    with current_app.open_resource("schema.sql") as fh:
        conn.executescript(fh.read().decode("utf-8"))
    _ensure_profile_columns(conn)
    conn.commit()


def _ensure_profile_columns(conn: sqlite3.Connection) -> None:
    """Add profile columns to databases created before staff/student profiles."""
    additions = {
        "users": {"phone": "TEXT", "email": "TEXT", "photo_key": "TEXT"},
        "students": {"phone": "TEXT", "email": "TEXT", "photo_key": "TEXT"},
        "online_quizzes": {
            "starts_at": "TEXT NOT NULL DEFAULT ''",
            "duration_minutes": "INTEGER NOT NULL DEFAULT 30",
            "security_enabled": "INTEGER NOT NULL DEFAULT 1",
        },
        "online_quiz_attempts": {
            "status": "TEXT NOT NULL DEFAULT 'submitted'",
            "started_at": "TEXT",
            "deadline_at": "TEXT",
            "violation_count": "INTEGER NOT NULL DEFAULT 0",
            "violation_reason": "TEXT NOT NULL DEFAULT ''",
        },
    }
    tables = {
        row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    for table, columns in additions.items():
        if table not in tables:
            continue
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, declaration in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()
