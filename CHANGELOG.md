# Changelog

## Professional edition
**Added**
- Change your own password (`/account/password`); no admin or command line needed.
- Import students from CSV: all-or-nothing, safe to re-upload, creates missing classes, downloadable template.
- Reports: per-student attendance for a date range and class, low-attendance highlighting, CSV export (formula-injection safe) and print view.
- Dashboard shows today's sessions with live counts and shortcuts.
- Attendance screen: colour-coded choices, live totals, sticky Save/Finalize bar.
- `flask --app run backup`: consistent database backup with retention (SQLite online backup).
- `/health` endpoint, Dockerfile, docker-compose.yml and a GitHub Actions workflow.

**Changed**
- New navy theme with dark mode; system fonts only (no third-party requests).
- Strict Content-Security-Policy: scripts moved to `static/app.js`; no inline scripts or handlers.
- `run.py` reads `HOST` and `PORT`.

**Unchanged**: database schema, roles/permissions, WhatsApp rule and queue logic.
