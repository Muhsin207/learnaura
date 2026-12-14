-- Database schema (SQLite). Idempotent: safe to run on every start.

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    full_name     TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL CHECK (role IN ('admin', 'teacher', 'viewer')),
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,   -- consecutive failed logins
    locked_until    TEXT,                         -- UTC timestamp; NULL = not locked
    phone           TEXT,
    email           TEXT,
    photo_key       TEXT
);

CREATE TABLE IF NOT EXISTS classes (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS class_timetable (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id   INTEGER NOT NULL REFERENCES classes (id) ON DELETE CASCADE,
    teacher_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time TEXT    NOT NULL,
    end_time   TEXT    NOT NULL,
    subject    TEXT    NOT NULL,
    room       TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL,
    CHECK (start_time < end_time)
);

CREATE TABLE IF NOT EXISTS students (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id       INTEGER NOT NULL REFERENCES classes (id),
    roll_no        TEXT    NOT NULL,
    name           TEXT    NOT NULL,
    guardian_name  TEXT    NOT NULL DEFAULT '',
    guardian_phone TEXT    NOT NULL,              -- normalised E.164, e.g. +919876543210
    phone          TEXT,
    email          TEXT,
    photo_key      TEXT,
    is_active      INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT    NOT NULL,
    UNIQUE (class_id, roll_no)
);

-- One attendance "session" = one class on one date (and optional period/title).
CREATE TABLE IF NOT EXISTS attendance_sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id     INTEGER NOT NULL REFERENCES classes (id),
    session_date TEXT    NOT NULL,                -- ISO date YYYY-MM-DD
    title        TEXT    NOT NULL DEFAULT 'Full day',
    status       TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'finalized')),
    created_by   INTEGER NOT NULL REFERENCES users (id),
    created_at   TEXT    NOT NULL,
    finalized_by INTEGER REFERENCES users (id),
    finalized_at TEXT,
    UNIQUE (class_id, session_date, title)
);

CREATE TABLE IF NOT EXISTS attendance_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES attendance_sessions (id) ON DELETE CASCADE,
    student_id  INTEGER NOT NULL REFERENCES students (id),
    status      TEXT    NOT NULL CHECK (status IN ('present', 'absent', 'late')),
    marked_by   INTEGER NOT NULL REFERENCES users (id),
    marked_at   TEXT    NOT NULL,
    auto_marked INTEGER NOT NULL DEFAULT 0,       -- 1 = set to absent automatically at finalize
    UNIQUE (session_id, student_id)
);

-- Outbound guardian messages. UNIQUE (session_id, student_id) guarantees a guardian
-- is never queued twice for the same session, even if finalize is retried.
CREATE TABLE IF NOT EXISTS notifications (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id          INTEGER NOT NULL REFERENCES attendance_sessions (id) ON DELETE CASCADE,
    student_id          INTEGER NOT NULL REFERENCES students (id),
    phone               TEXT    NOT NULL,
    message             TEXT    NOT NULL,
    status              TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    provider_message_id TEXT,
    error               TEXT,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    sent_at             TEXT,
    UNIQUE (session_id, student_id)
);

-- Class-wide parent announcements, with an individual delivery record per guardian.
CREATE TABLE IF NOT EXISTS whatsapp_broadcasts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id   INTEGER NOT NULL REFERENCES classes (id),
    created_by INTEGER NOT NULL REFERENCES users (id),
    message    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS whatsapp_broadcast_recipients (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    broadcast_id        INTEGER NOT NULL REFERENCES whatsapp_broadcasts (id) ON DELETE CASCADE,
    student_id          INTEGER NOT NULL REFERENCES students (id),
    phone               TEXT    NOT NULL,
    status              TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    provider_message_id TEXT,
    error               TEXT,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    sent_at             TEXT,
    UNIQUE (broadcast_id, student_id)
);

CREATE TABLE IF NOT EXISTS teacher_daily_reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date TEXT   NOT NULL UNIQUE,
    created_by INTEGER NOT NULL REFERENCES users (id),
    created_at TEXT   NOT NULL
);

CREATE TABLE IF NOT EXISTS teacher_daily_report_recipients (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id           INTEGER NOT NULL REFERENCES teacher_daily_reports (id) ON DELETE CASCADE,
    teacher_id          INTEGER NOT NULL REFERENCES users (id),
    phone               TEXT    NOT NULL,
    message             TEXT    NOT NULL,
    status              TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    provider_message_id TEXT,
    error               TEXT,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    sent_at             TEXT,
    UNIQUE (report_id, teacher_id)
);

CREATE TABLE IF NOT EXISTS portal_accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id      INTEGER NOT NULL REFERENCES students (id),
    account_type    TEXT    NOT NULL CHECK (account_type IN ('student', 'parent')),
    username        TEXT    NOT NULL UNIQUE,
    password_hash   TEXT    NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,
    created_at      TEXT    NOT NULL,
    UNIQUE (student_id, account_type)
);

CREATE TABLE IF NOT EXISTS portal_invites (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id   INTEGER NOT NULL REFERENCES students (id),
    account_type TEXT    NOT NULL CHECK (account_type IN ('student', 'parent')),
    token_hash   TEXT    NOT NULL UNIQUE,
    phone        TEXT    NOT NULL,
    created_by   INTEGER NOT NULL REFERENCES users (id),
    created_at   TEXT    NOT NULL,
    expires_at   TEXT    NOT NULL,
    sent_at      TEXT,
    used_at      TEXT,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS study_documents (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id          INTEGER NOT NULL REFERENCES classes (id),
    subject           TEXT    NOT NULL,
    title             TEXT    NOT NULL,
    original_filename TEXT    NOT NULL,
    storage_key       TEXT    NOT NULL UNIQUE,
    content_type      TEXT    NOT NULL,
    file_size         INTEGER NOT NULL,
    uploaded_by       INTEGER NOT NULL REFERENCES users (id),
    uploaded_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS video_lessons (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id          INTEGER NOT NULL REFERENCES classes (id),
    subject           TEXT    NOT NULL,
    chapter           TEXT    NOT NULL,
    title             TEXT    NOT NULL,
    description       TEXT    NOT NULL DEFAULT '',
    duration_minutes  INTEGER NOT NULL CHECK (duration_minutes BETWEEN 1 AND 180),
    video_filename    TEXT    NOT NULL,
    video_storage_key TEXT    NOT NULL UNIQUE,
    video_content_type TEXT   NOT NULL,
    video_file_size   INTEGER NOT NULL,
    pdf_filename      TEXT,
    pdf_storage_key   TEXT UNIQUE,
    uploaded_by       INTEGER NOT NULL REFERENCES users (id),
    uploaded_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS video_progress (
    video_id         INTEGER NOT NULL REFERENCES video_lessons (id) ON DELETE CASCADE,
    student_id       INTEGER NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    position_seconds REAL    NOT NULL DEFAULT 0,
    furthest_seconds REAL    NOT NULL DEFAULT 0,
    watched_seconds  REAL    NOT NULL DEFAULT 0,
    updated_at       TEXT    NOT NULL,
    completed_at     TEXT,
    PRIMARY KEY (video_id, student_id)
);

CREATE TABLE IF NOT EXISTS video_notes (
    video_id   INTEGER NOT NULL REFERENCES video_lessons (id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    note       TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (video_id, student_id)
);

CREATE TABLE IF NOT EXISTS class_tests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id     INTEGER NOT NULL REFERENCES classes (id),
    subject      TEXT    NOT NULL,
    title        TEXT    NOT NULL,
    test_date    TEXT    NOT NULL,
    max_marks    REAL    NOT NULL CHECK (max_marks > 0),
    status       TEXT    NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
    created_by   INTEGER NOT NULL REFERENCES users (id),
    created_at   TEXT    NOT NULL,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS test_marks (
    test_id    INTEGER NOT NULL REFERENCES class_tests (id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students (id),
    marks      REAL    NOT NULL CHECK (marks >= 0),
    updated_by INTEGER NOT NULL REFERENCES users (id),
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (test_id, student_id)
);

CREATE TABLE IF NOT EXISTS online_quizzes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id     INTEGER NOT NULL REFERENCES classes (id),
    subject      TEXT NOT NULL,
    title        TEXT NOT NULL,
    instructions TEXT NOT NULL DEFAULT '',
    starts_at    TEXT NOT NULL DEFAULT '',
    duration_minutes INTEGER NOT NULL DEFAULT 30 CHECK (duration_minutes BETWEEN 1 AND 180),
    security_enabled INTEGER NOT NULL DEFAULT 1 CHECK (security_enabled IN (0, 1)),
    status       TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
    created_by   INTEGER NOT NULL REFERENCES users (id),
    created_at   TEXT NOT NULL,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS online_quiz_questions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id        INTEGER NOT NULL REFERENCES online_quizzes (id) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    prompt         TEXT NOT NULL,
    option_a       TEXT NOT NULL,
    option_b       TEXT NOT NULL,
    option_c       TEXT NOT NULL,
    option_d       TEXT NOT NULL,
    correct_option TEXT NOT NULL CHECK (correct_option IN ('A', 'B', 'C', 'D')),
    points         INTEGER NOT NULL DEFAULT 1 CHECK (points BETWEEN 1 AND 100),
    UNIQUE (quiz_id, position),
    UNIQUE (quiz_id, id)
);

CREATE TABLE IF NOT EXISTS online_quiz_attempts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id      INTEGER NOT NULL REFERENCES online_quizzes (id) ON DELETE CASCADE,
    student_id   INTEGER NOT NULL REFERENCES students (id),
    score        INTEGER NOT NULL CHECK (score >= 0),
    max_score    INTEGER NOT NULL CHECK (max_score > 0),
    submitted_at TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'submitted'
                 CHECK (status IN ('in_progress', 'submitted', 'missed', 'expired', 'violation')),
    started_at   TEXT,
    deadline_at  TEXT,
    violation_count INTEGER NOT NULL DEFAULT 0 CHECK (violation_count >= 0),
    violation_reason TEXT NOT NULL DEFAULT '',
    UNIQUE (quiz_id, student_id),
    UNIQUE (id, quiz_id)
);

CREATE TABLE IF NOT EXISTS online_quiz_answers (
    attempt_id      INTEGER NOT NULL,
    quiz_id         INTEGER NOT NULL,
    question_id     INTEGER NOT NULL,
    selected_option TEXT NOT NULL CHECK (selected_option IN ('A', 'B', 'C', 'D')),
    PRIMARY KEY (attempt_id, question_id),
    FOREIGN KEY (attempt_id, quiz_id)
        REFERENCES online_quiz_attempts (id, quiz_id) ON DELETE CASCADE,
    FOREIGN KEY (quiz_id, question_id)
        REFERENCES online_quiz_questions (quiz_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS in_app_notifications (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient_user_id          INTEGER REFERENCES users (id) ON DELETE CASCADE,
    recipient_portal_account_id INTEGER REFERENCES portal_accounts (id) ON DELETE CASCADE,
    created_by                 INTEGER REFERENCES users (id) ON DELETE SET NULL,
    event_type                 TEXT NOT NULL,
    title                      TEXT NOT NULL,
    body                       TEXT NOT NULL,
    link                       TEXT NOT NULL DEFAULT '',
    event_key                  TEXT NOT NULL UNIQUE,
    created_at                 TEXT NOT NULL,
    read_at                    TEXT,
    CHECK (
        (recipient_user_id IS NOT NULL AND recipient_portal_account_id IS NULL)
        OR (recipient_user_id IS NULL AND recipient_portal_account_id IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS notification_preferences (
    event_type TEXT PRIMARY KEY,
    enabled    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_by INTEGER NOT NULL REFERENCES users (id),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS password_reset_otps (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    challenge_hash TEXT NOT NULL UNIQUE,
    account_type   TEXT NOT NULL CHECK (account_type IN ('staff', 'student', 'parent')),
    account_id     INTEGER,
    phone          TEXT NOT NULL,
    otp_hash       TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    sent_at        TEXT,
    consumed_at    TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    send_error     TEXT
);

CREATE INDEX IF NOT EXISTS idx_password_reset_phone ON password_reset_otps (phone, created_at);

CREATE TABLE IF NOT EXISTS captcha_challenges (
    token_hash   TEXT PRIMARY KEY,
    answer_hash  TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    used_at      TEXT
);

CREATE TABLE IF NOT EXISTS feedback_questions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id    INTEGER REFERENCES classes (id),
    question    TEXT NOT NULL,
    created_by  INTEGER NOT NULL REFERENCES users (id),
    created_at  TEXT NOT NULL,
    closes_at   TEXT,
    is_active   INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS feedback_responses (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id  INTEGER NOT NULL REFERENCES feedback_questions (id) ON DELETE CASCADE,
    student_id   INTEGER NOT NULL REFERENCES students (id),
    response     TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE (question_id, student_id)
);

CREATE TABLE IF NOT EXISTS student_complaints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  INTEGER NOT NULL REFERENCES students (id),
    subject     TEXT NOT NULL,
    message     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new'
                CHECK (status IN ('new', 'in_review', 'resolved')),
    admin_note  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_students_class     ON students (class_id, is_active);
CREATE INDEX IF NOT EXISTS idx_timetable_class_day ON class_timetable (class_id, weekday, start_time);
CREATE INDEX IF NOT EXISTS idx_timetable_teacher_day ON class_timetable (teacher_id, weekday, start_time);
CREATE INDEX IF NOT EXISTS idx_records_session    ON attendance_records (session_id);
CREATE INDEX IF NOT EXISTS idx_notifications_stat ON notifications (status, attempts);
CREATE INDEX IF NOT EXISTS idx_broadcast_recipients_status
    ON whatsapp_broadcast_recipients (broadcast_id, status, attempts);
CREATE INDEX IF NOT EXISTS idx_portal_invites_token ON portal_invites (token_hash, expires_at);
CREATE INDEX IF NOT EXISTS idx_study_documents_class ON study_documents (class_id, uploaded_at);
CREATE INDEX IF NOT EXISTS idx_video_lessons_class ON video_lessons (class_id, uploaded_at);
CREATE INDEX IF NOT EXISTS idx_video_progress_student ON video_progress (student_id, video_id);
CREATE INDEX IF NOT EXISTS idx_class_tests_class ON class_tests (class_id, test_date, status);
CREATE INDEX IF NOT EXISTS idx_online_quizzes_class ON online_quizzes (class_id, status, published_at);
CREATE INDEX IF NOT EXISTS idx_online_quiz_attempts_student ON online_quiz_attempts (student_id, quiz_id);
CREATE INDEX IF NOT EXISTS idx_app_notifications_user
    ON in_app_notifications (recipient_user_id, read_at, created_at);
CREATE INDEX IF NOT EXISTS idx_app_notifications_portal
    ON in_app_notifications (recipient_portal_account_id, read_at, created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_questions_class ON feedback_questions (class_id, is_active);
CREATE INDEX IF NOT EXISTS idx_feedback_responses_question ON feedback_responses (question_id, student_id);
CREATE INDEX IF NOT EXISTS idx_student_complaints_status ON student_complaints (status, created_at);
