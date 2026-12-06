CREATE TABLE IF NOT EXISTS workspace_sessions (
    session_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_sequence INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS workspace_turns (
    sequence INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id),
    request_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    incomplete INTEGER NOT NULL,
    pending_approvals INTEGER NOT NULL DEFAULT 0,
    UNIQUE (session_id, request_id)
);

CREATE INDEX IF NOT EXISTS workspace_turns_by_session ON workspace_turns (session_id, sequence);
CREATE INDEX IF NOT EXISTS workspace_unfinished ON workspace_turns (sequence) WHERE incomplete = 1;
CREATE INDEX IF NOT EXISTS workspace_pending ON workspace_turns (session_id) WHERE pending_approvals > 0;

CREATE VIRTUAL TABLE IF NOT EXISTS workspace_turns_fts USING fts5(user_tokens, reply_tokens, artifact_tokens);

CREATE TABLE IF NOT EXISTS workspace_artifacts (
    task_id TEXT NOT NULL,
    file_index INTEGER NOT NULL,
    path TEXT NOT NULL,
    revision TEXT,
    PRIMARY KEY (task_id, file_index)
);

CREATE TABLE IF NOT EXISTS workspace_context (
    session_id TEXT PRIMARY KEY REFERENCES workspace_sessions(session_id),
    state_json TEXT NOT NULL
);
