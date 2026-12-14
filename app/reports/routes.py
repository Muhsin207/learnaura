import csv
import io
from datetime import date

from flask import Response, current_app, flash, render_template, request

from ..db import get_db
from ..security import permission_required
from ..utils import csv_safe, local_today, to_int
from . import bp
from .service import build_report, summarize


def _parse_date(value, default: date) -> date:
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return default


@bp.route("/")
@permission_required("attendance.view")
def index():
    db = get_db()
    today = local_today(current_app.config["TIMEZONE"])
    start = _parse_date(request.args.get("start"), today.replace(day=1))
    end = _parse_date(request.args.get("end"), today)
    if start > end:
        flash("The start date was after the end date, so the dates were swapped.", "warning")
        start, end = end, start
    class_id = to_int(request.args.get("class_id"))
    rows = build_report(db, start.isoformat(), end.isoformat(), class_id)

    if request.args.get("export") == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Class", "Roll", "Name", "Present", "Late", "Absent", "Sessions", "Attendance %"])
        for r in rows:
            writer.writerow([csv_safe(r["class_name"]), csv_safe(r["roll_no"]), csv_safe(r["name"]),
                             r["present"], r["late"], r["absent"], r["total"], r["percent"]])
        return Response(
            buffer.getvalue(), mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="attendance_{start}_{end}.csv"'})

    classes = db.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    return render_template(
        "reports/index.html", rows=rows, summary=summarize(rows), classes=classes,
        class_id=class_id, start=start.isoformat(), end=end.isoformat(),
        low=current_app.config["LOW_ATTENDANCE_PERCENT"])
