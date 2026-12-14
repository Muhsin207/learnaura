"""Report queries. Only FINALIZED sessions count, so half-marked sessions never skew results."""


def build_report(db, start: str, end: str, class_id=None) -> list[dict]:
    """Per-student totals between two ISO dates (inclusive).

    Late counts as attended, matching the rule that late students are treated as present.
    """
    sql = """SELECT st.id, st.roll_no, st.name, c.name AS class_name,
                    SUM(r.status = 'present') AS present,
                    SUM(r.status = 'late')    AS late,
                    SUM(r.status = 'absent')  AS absent,
                    COUNT(r.id)               AS total
             FROM attendance_records r
             JOIN attendance_sessions s ON s.id = r.session_id AND s.status = 'finalized'
             JOIN students st ON st.id = r.student_id
             JOIN classes c ON c.id = st.class_id
             WHERE s.session_date BETWEEN ? AND ?"""
    params = [start, end]
    if class_id is not None:
        sql += " AND st.class_id = ?"
        params.append(class_id)
    sql += " GROUP BY st.id ORDER BY c.name, LENGTH(st.roll_no), st.roll_no"
    rows = []
    for row in db.execute(sql, params):
        item = dict(row)
        item["percent"] = round((item["present"] + item["late"]) * 100 / item["total"], 1)
        rows.append(item)
    return rows


def summarize(rows: list[dict]) -> dict:
    total = sum(r["total"] for r in rows)
    attended = sum(r["present"] + r["late"] for r in rows)
    return {
        "students": len(rows),
        "present": sum(r["present"] for r in rows),
        "late": sum(r["late"] for r in rows),
        "absent": sum(r["absent"] for r in rows),
        "percent": round(attended * 100 / total, 1) if total else None,
    }
