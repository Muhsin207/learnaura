"""Bulk import of students from CSV text.

All-or-nothing: every row is checked first; if any row is bad, nothing is written and the
user gets a list of the problems to fix. Existing students (same class + roll number) are
skipped, so the same file can be uploaded again safely.
"""
import csv
import io

from ..utils import normalize_phone, utcnow

MAX_ROWS = 2000
MAX_SHOWN_ERRORS = 25
REQUIRED = ("class", "roll_no", "name", "guardian_phone")
ALIASES = {
    "class_name": "class", "grade": "class", "section": "class",
    "roll": "roll_no", "rollno": "roll_no", "roll_number": "roll_no", "roll_no.": "roll_no",
    "student_name": "name", "student": "name",
    "guardian": "guardian_name", "parent": "guardian_name", "parent_name": "guardian_name",
    "phone": "guardian_phone", "whatsapp": "guardian_phone", "mobile": "guardian_phone",
    "guardian_whatsapp": "guardian_phone", "guardian_mobile": "guardian_phone",
}

SAMPLE_CSV = (
    "class,roll_no,name,guardian_name,guardian_phone\n"
    "7B,1,Aarav Kumar,Rakesh Kumar,+919876543210\n"
    "7B,2,Meera Shah,Anita Shah,9876501234\n"
)


def _canonical(header: str) -> str:
    key = (header or "").strip().lower().replace(" ", "_")
    return ALIASES.get(key, key)


def import_students(db, text: str, default_country_code: str = "91") -> dict:
    result = {"created": 0, "skipped": 0, "classes_created": 0, "errors": [], "error_count": 0}

    def fail(message):
        result["error_count"] += 1
        if len(result["errors"]) < MAX_SHOWN_ERRORS:
            result["errors"].append(message)

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        fail("The file is empty.")
        return result
    columns = {}                                   # canonical name -> header as written
    for header in reader.fieldnames:
        columns.setdefault(_canonical(header), header)
    missing = [c for c in REQUIRED if c not in columns]
    if missing:
        fail("Missing column(s): " + ", ".join(missing) + ". Download the template to see the format.")
        return result

    class_ids = {r["name"].lower(): r["id"] for r in db.execute("SELECT id, name FROM classes")}
    existing = {(r["class_id"], r["roll_no"]) for r in db.execute("SELECT class_id, roll_no FROM students")}
    new_classes = {}                               # lower-case name -> display name
    to_insert, seen = [], set()

    def cell(row, name):
        header = columns.get(name)
        return (row.get(header) or "").strip() if header else ""

    for line, row in enumerate(reader, start=2):   # line 1 is the header
        if len(to_insert) + result["skipped"] >= MAX_ROWS:
            fail(f"Too many rows: the limit is {MAX_ROWS} per file. Split the file.")
            break
        if not any((v or "").strip() for k, v in row.items() if k is not None):
            continue                               # blank line
        class_name, roll_no, name = cell(row, "class"), cell(row, "roll_no"), cell(row, "name")
        guardian_name = cell(row, "guardian_name")
        phone = normalize_phone(cell(row, "guardian_phone"), default_country_code)
        problems = []
        if not class_name or len(class_name) > 50:
            problems.append("class is required (max 50 characters)")
        if not roll_no or len(roll_no) > 20:
            problems.append("roll_no is required (max 20 characters)")
        if not name or len(name) > 100:
            problems.append("name is required (max 100 characters)")
        if len(guardian_name) > 100:
            problems.append("guardian_name is too long (max 100 characters)")
        if phone is None:
            problems.append("guardian_phone is not a valid number (format the column as text, "
                            "e.g. +919876543210)")
        if problems:
            fail(f"Line {line}: " + "; ".join(problems) + ".")
            continue

        key = class_name.lower()
        class_id = class_ids.get(key)
        if (class_id, roll_no) in existing:
            result["skipped"] += 1
            continue
        if (key, roll_no) in seen:
            fail(f"Line {line}: roll number {roll_no} appears twice for class {class_name}.")
            continue
        seen.add((key, roll_no))
        if class_id is None:
            new_classes.setdefault(key, class_name)
        to_insert.append((key, roll_no, name, guardian_name, phone))

    if result["error_count"]:
        return result                              # nothing written

    try:
        for key, display in new_classes.items():
            class_ids[key] = db.execute("INSERT INTO classes (name) VALUES (?)", (display,)).lastrowid
        now = utcnow()
        for key, roll_no, name, guardian_name, phone in to_insert:
            db.execute(
                """INSERT INTO students (class_id, roll_no, name, guardian_name, guardian_phone, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""", (class_ids[key], roll_no, name, guardian_name, phone, now))
        db.commit()
    except Exception:
        db.rollback()
        raise
    result["created"] = len(to_insert)
    result["classes_created"] = len(new_classes)
    return result
