"""Command-line tools (run with `flask --app run <command>`):

    create-user      create a user (use this for the first admin)
    reset-password   set a new password for an existing user (also unlocks the account)
    send-pending     deliver queued WhatsApp messages (suitable for a cron job)
    backup           write a consistent copy of the database (suitable for a cron job)
"""
import sqlite3
from datetime import datetime
from pathlib import Path

import click
from flask import current_app

from .db import get_db
from .notifications.service import dispatch_pending
from .security import ROLES, hash_password
from .utils import utcnow


def _check_password(password: str) -> None:
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters.")


def register_commands(app):
    @app.cli.command("create-user")
    @click.option("--username", prompt=True)
    @click.option("--full-name", prompt=True)
    @click.option("--role", type=click.Choice(ROLES), default="admin", show_default=True)
    @click.password_option(confirmation_prompt=True)
    def create_user(username, full_name, role, password):
        """Create a user."""
        username = username.strip().lower()
        _check_password(password)
        db = get_db()
        try:
            db.execute(
                "INSERT INTO users (username, full_name, password_hash, role, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (username, full_name.strip(), hash_password(password), role, utcnow()))
            db.commit()
        except sqlite3.IntegrityError:
            raise click.ClickException(f"Username {username!r} already exists.") from None
        click.echo(f"Created {role} user {username!r}.")

    @app.cli.command("reset-password")
    @click.option("--username", prompt=True)
    @click.password_option(confirmation_prompt=True)
    def reset_password(username, password):
        """Set a new password for an existing user."""
        _check_password(password)
        db = get_db()
        changed = db.execute(
            "UPDATE users SET password_hash = ?, failed_attempts = 0, locked_until = NULL "
            "WHERE username = ?", (hash_password(password), username.strip().lower())).rowcount
        db.commit()
        if not changed:
            raise click.ClickException(f"No user named {username!r}.")
        click.echo("Password updated.")

    @app.cli.command("send-pending")
    @click.option("--include-failed", is_flag=True, help="Also retry failed messages.")
    def send_pending(include_failed):
        """Send queued WhatsApp messages (no time limit)."""
        provider = current_app.extensions["whatsapp_provider"]
        if provider is None:
            raise click.ClickException(
                "Automatic sending is unavailable in click-to-chat mode; send from the attendance sheet.")
        outcome = dispatch_pending(get_db(), provider,
                                   include_failed=include_failed)
        click.echo(f"sent={outcome['sent']} failed={outcome['failed']}")

    @app.cli.command("backup")
    @click.option("--to", "dest", type=click.Path(dir_okay=False), default=None,
                  help="Backup file. Default: <database folder>/backups/attendance-<timestamp>.sqlite3")
    @click.option("--keep", type=int, default=14, show_default=True,
                  help="With the default location, keep only this many newest backups.")
    def backup(dest, keep):
        """Copy the database safely while the app is running (SQLite online backup)."""
        source = Path(current_app.config["DATABASE"])
        if not source.exists():
            raise click.ClickException(f"Database not found: {source}")
        default_dir = source.parent / "backups"
        target = Path(dest) if dest else default_dir / f"attendance-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
        target.parent.mkdir(parents=True, exist_ok=True)
        src, dst = sqlite3.connect(source), sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        click.echo(f"Backup written to {target}")
        if not dest and keep > 0:
            for old in sorted(default_dir.glob("attendance-*.sqlite3"))[:-keep]:
                old.unlink()
