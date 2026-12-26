-- Supabase Postgres schema for VTU Apply Portal
-- Follows Supabase Postgres Best Practices: IDENTITY PKs, BYTEA secrets, FK indexes, and RLS enabled.

CREATE TABLE IF NOT EXISTS public.users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    is_owner INTEGER NOT NULL DEFAULT 0,
    department TEXT NOT NULL DEFAULT 'CSE',
    custom_keywords TEXT NOT NULL DEFAULT '',
    internship_types TEXT NOT NULL DEFAULT 'Free,Stipend',
    resume_text TEXT NOT NULL DEFAULT '',
    vtu_email TEXT NOT NULL DEFAULT '',
    vtu_password_enc BYTEA,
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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON public.users (LOWER(username));
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON public.users (LOWER(email));

CREATE TABLE IF NOT EXISTS public.applications (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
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
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(user_id, internship_key)
);

CREATE TABLE IF NOT EXISTS public.runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('manual','scheduled','dry_run')),
    status TEXT NOT NULL DEFAULT 'running',
    checked_count INTEGER NOT NULL DEFAULT 0,
    applied_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    full_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS public.messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    sender_role TEXT NOT NULL CHECK (sender_role IN ('user','admin')),
    body TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_apps_user_status ON public.applications (user_id, status);
CREATE INDEX IF NOT EXISTS idx_runs_user_started ON public.runs (user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_id ON public.messages (user_id, id);

-- Enable Row Level Security on all public tables with no anon/authenticated policies
-- so Supabase Data API never exposes portal data; only the backend Postgres connection accesses it.
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.applications ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;
