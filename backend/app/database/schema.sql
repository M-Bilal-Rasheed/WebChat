-- WebChat PostgreSQL schema
-- Applied automatically on startup; every statement is idempotent.
-- Timestamps are stored as UTC in TIMESTAMP columns.
-- Requires PostgreSQL 13+ (gen_random_uuid is built in).
-- Tables are created in the schema named by DATABASE_SCHEMA (default "webchat"),
-- which the app sets as the search path, so other apps' tables in the same database are untouched.

-- ---------------------------------------------------------------
-- Accounts
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email                TEXT NOT NULL,
    name                 TEXT NOT NULL,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user', 'agent')),
    owner_id             UUID REFERENCES users (id) ON DELETE SET NULL,
    assigned_site_ids    TEXT[] NOT NULL DEFAULT '{}',
    must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
    is_active            BOOLEAN NOT NULL DEFAULT TRUE,
    created_at           TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at           TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_key ON users (lower(email));
CREATE INDEX IF NOT EXISTS users_role_owner_idx ON users (role, owner_id);

-- ---------------------------------------------------------------
-- Sites and their settings
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sites (
    site_id            TEXT PRIMARY KEY,
    user_id            UUID REFERENCES users (id) ON DELETE SET NULL,
    name               TEXT NOT NULL,
    url                TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'pending',
    has_documents      BOOLEAN NOT NULL DEFAULT FALSE,
    config             JSONB NOT NULL DEFAULT '{}'::jsonb,   -- widget appearance, behavior, security, quick prompts
    handoff_config     JSONB,                                -- business hours and handoff rules
    crawl_schedule     JSONB,                                -- scheduled re-crawl settings
    created_at         TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at         TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS sites_user_idx ON sites (user_id);
CREATE INDEX IF NOT EXISTS sites_schedule_enabled_idx ON sites (((crawl_schedule ->> 'enabled')::boolean));

-- ---------------------------------------------------------------
-- Knowledge: crawled pages, uploaded documents, crawl jobs
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pages (
    url          TEXT PRIMARY KEY,
    title        TEXT NOT NULL DEFAULT '',
    content      TEXT NOT NULL DEFAULT '',
    chunk_count  INTEGER NOT NULL DEFAULT 0,
    metadata     JSONB NOT NULL DEFAULT '{}'::jsonb,
    status       TEXT NOT NULL DEFAULT 'indexed',
    last_crawled TIMESTAMP,
    created_at   TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    site_id      TEXT
);
ALTER TABLE pages ADD COLUMN IF NOT EXISTS site_id TEXT;  -- tables made before pages had it
CREATE INDEX IF NOT EXISTS pages_site_idx ON pages (site_id);

CREATE TABLE IF NOT EXISTS documents (
    doc_id         TEXT PRIMARY KEY,
    site_id        TEXT NOT NULL REFERENCES sites (site_id) ON DELETE CASCADE,
    filename       TEXT NOT NULL,
    file_type      TEXT NOT NULL,
    word_count     INTEGER NOT NULL DEFAULT 0,
    char_count     INTEGER NOT NULL DEFAULT 0,
    metadata       JSONB NOT NULL DEFAULT '{}'::jsonb,
    status         TEXT NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'indexed', 'error')),
    chunks_created INTEGER NOT NULL DEFAULT 0,
    error          TEXT,
    uploaded_by    TEXT,
    uploaded_at    TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    indexed_at     TIMESTAMP
);
CREATE INDEX IF NOT EXISTS documents_site_idx ON documents (site_id);

CREATE TABLE IF NOT EXISTS crawl_jobs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    site_id       TEXT REFERENCES sites (site_id) ON DELETE CASCADE,
    target_url    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'completed', 'failed')),
    pages_crawled INTEGER NOT NULL DEFAULT 0,
    pages_indexed INTEGER NOT NULL DEFAULT 0,
    errors        TEXT[] NOT NULL DEFAULT '{}',
    trigger       TEXT NOT NULL DEFAULT 'manual',
    created_at    TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at    TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    completed_at  TIMESTAMP
);
CREATE INDEX IF NOT EXISTS crawl_jobs_site_idx ON crawl_jobs (site_id, created_at DESC);
CREATE INDEX IF NOT EXISTS crawl_jobs_url_idx ON crawl_jobs (target_url, created_at DESC);

-- Where a batched crawl has got to (serverless hosting runs a crawl as a chain of short batches)
CREATE TABLE IF NOT EXISTS crawl_progress (
    job_id           UUID PRIMARY KEY REFERENCES crawl_jobs (id) ON DELETE CASCADE,
    site_id          TEXT,
    start_url        TEXT NOT NULL,
    max_pages        INTEGER NOT NULL,
    include_patterns TEXT[] NOT NULL DEFAULT '{}',
    exclude_patterns TEXT[] NOT NULL DEFAULT '{}',
    queue            TEXT[] NOT NULL DEFAULT '{}',
    visited          TEXT[] NOT NULL DEFAULT '{}',
    sitemap_read     BOOLEAN NOT NULL DEFAULT FALSE,
    pages_crawled    INTEGER NOT NULL DEFAULT 0,
    pages_indexed    INTEGER NOT NULL DEFAULT 0,
    failures         INTEGER NOT NULL DEFAULT 0,
    self_url         TEXT,
    lease_until      TIMESTAMP,
    lease_token      TEXT,
    updated_at       TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
ALTER TABLE crawl_progress ADD COLUMN IF NOT EXISTS lease_token TEXT;

-- ---------------------------------------------------------------
-- Conversations
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
    session_id          TEXT PRIMARY KEY,
    site_id             TEXT REFERENCES sites (site_id) ON DELETE CASCADE,
    status              TEXT NOT NULL DEFAULT 'open',
    priority            TEXT NOT NULL DEFAULT 'medium',
    tags                TEXT[] NOT NULL DEFAULT '{}',
    unread              BOOLEAN NOT NULL DEFAULT TRUE,
    visitor_name        TEXT,
    visitor_email       TEXT,
    satisfaction_rating SMALLINT CHECK (satisfaction_rating BETWEEN 1 AND 5),
    first_response_at   TIMESTAMP,
    resolved_at         TIMESTAMP,
    created_at          TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at          TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS conversations_site_updated_idx ON conversations (site_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS conversations_updated_idx ON conversations (updated_at DESC);
CREATE INDEX IF NOT EXISTS conversations_tags_idx ON conversations USING GIN (tags);

CREATE TABLE IF NOT EXISTS messages (
    id               BIGSERIAL PRIMARY KEY,
    message_id       TEXT NOT NULL UNIQUE,
    session_id       TEXT NOT NULL REFERENCES conversations (session_id) ON DELETE CASCADE,
    position         INTEGER NOT NULL,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'agent')),
    content          TEXT NOT NULL,
    sources          JSONB NOT NULL DEFAULT '[]'::jsonb,
    metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,
    response_time_ms INTEGER,
    feedback         TEXT CHECK (feedback IN ('positive', 'negative')),
    feedback_at      TIMESTAMP,
    qa_pair_id       TEXT,
    created_at       TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    UNIQUE (session_id, position)
);
CREATE INDEX IF NOT EXISTS messages_created_idx ON messages (created_at);
CREATE INDEX IF NOT EXISTS messages_content_fts_idx ON messages USING GIN (to_tsvector('simple', content));

CREATE TABLE IF NOT EXISTS conversation_notes (
    note_id    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id TEXT NOT NULL REFERENCES conversations (session_id) ON DELETE CASCADE,
    content    TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS conversation_notes_session_idx ON conversation_notes (session_id, created_at);

CREATE TABLE IF NOT EXISTS long_term_memory (
    user_id    TEXT PRIMARY KEY,
    memory     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- ---------------------------------------------------------------
-- Human handoff
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS handoff_sessions (
    handoff_id            TEXT PRIMARY KEY,
    session_id            TEXT NOT NULL,
    site_id               TEXT NOT NULL REFERENCES sites (site_id) ON DELETE CASCADE,
    status                TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'resolved', 'abandoned')),
    reason                TEXT NOT NULL DEFAULT 'user_request',
    visitor_email         TEXT,
    visitor_name          TEXT,
    ai_summary            TEXT,
    ai_conversation       JSONB NOT NULL DEFAULT '[]'::jsonb,
    assigned_agent_id     TEXT,
    assigned_agent_name   TEXT,
    visitor_queue_signals INTEGER NOT NULL DEFAULT 0,
    created_at            TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at            TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    resolved_at           TIMESTAMP
);
CREATE INDEX IF NOT EXISTS handoff_sessions_site_status_idx ON handoff_sessions (site_id, status, created_at);
CREATE INDEX IF NOT EXISTS handoff_sessions_session_idx ON handoff_sessions (session_id, created_at DESC);

CREATE TABLE IF NOT EXISTS handoff_messages (
    id          TEXT PRIMARY KEY,
    handoff_id  TEXT NOT NULL REFERENCES handoff_sessions (handoff_id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    sender_name TEXT,
    created_at  TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS handoff_messages_handoff_idx ON handoff_messages (handoff_id, created_at);

-- ---------------------------------------------------------------
-- Trained answers
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS qa_pairs (
    id                   TEXT PRIMARY KEY,
    site_id              TEXT NOT NULL REFERENCES sites (site_id) ON DELETE CASCADE,
    question             TEXT NOT NULL,
    answer               TEXT NOT NULL,
    enabled              BOOLEAN NOT NULL DEFAULT TRUE,
    use_count            INTEGER NOT NULL DEFAULT 0,
    created_by           TEXT,
    source_session_id    TEXT,
    source_message_index INTEGER,
    created_at           TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at           TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS qa_pairs_site_enabled_idx ON qa_pairs (site_id, enabled);

-- ---------------------------------------------------------------
-- Platform-wide settings (white-label)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_usage (
    key   TEXT    NOT NULL,          -- what the limit counts: 'global' = every AI answer in the app
    day   DATE    NOT NULL,          -- UTC day
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (key, day)
);

CREATE TABLE IF NOT EXISTS platform_settings (
    key        TEXT PRIMARY KEY,
    value      JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
