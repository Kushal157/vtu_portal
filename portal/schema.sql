CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    is_owner INTEGER NOT NULL DEFAULT 0,
    department TEXT NOT NULL DEFAULT 'CSE',
    custom_keywords TEXT NOT NULL DEFAULT '',
    internship_types TEXT NOT NULL DEFAULT 'Free,Stipend',
    resume_text TEXT NOT NULL DEFAULT '',
    vtu_email TEXT NOT NULL DEFAULT '',
    vtu_password_enc BLOB,
    schedule_enabled INTEGER NOT NULL DEFAULT 0,
    schedule_interval_hours INTEGER NOT NULL DEFAULT 12,
    last_run_at TEXT,
    owner_sheet_id TEXT NOT NULL DEFAULT '',
    is_paid INTEGER NOT NULL DEFAULT 0,
    paid_at TEXT,
    payment_id TEXT NOT NULL DEFAULT '',
    payment_ref TEXT NOT NULL DEFAULT '',
    api_token TEXT NOT NULL DEFAULT '',
    account_uid TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    internship_key TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'APPLICATION',
    status TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'Portal Run',
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    internship_type TEXT NOT NULL DEFAULT '',
    stipend TEXT NOT NULL DEFAULT '',
    fee TEXT NOT NULL DEFAULT '',
    applied_date TEXT NOT NULL DEFAULT '',
    recruiter_message TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, internship_key)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('manual','scheduled','dry_run')),
    status TEXT NOT NULL DEFAULT 'running',
    checked_count INTEGER NOT NULL DEFAULT 0,
    applied_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    full_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sender_role TEXT NOT NULL CHECK (sender_role IN ('user','admin')),
    body TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_apps_user_status ON applications(user_id, status);
CREATE INDEX IF NOT EXISTS idx_runs_user_started ON runs(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_id ON messages(user_id, id);
