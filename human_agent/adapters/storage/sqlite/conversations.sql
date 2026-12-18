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

CREATE TABLE IF NOT EXISTS workspace_goals (
    project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    inflight TEXT NOT NULL DEFAULT '',
    state_json TEXT NOT NULL,
    PRIMARY KEY(project_key, session_id, goal_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS workspace_goal_running ON workspace_goals(project_key, session_id)
    WHERE inflight <> '';

-- The publication record survives a crash between permission checking and a file write.
CREATE TABLE IF NOT EXISTS acceptance_intents (
    project_key TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL, step_key TEXT NOT NULL, root TEXT NOT NULL, request_id TEXT NOT NULL,
    repairs INTEGER NOT NULL CHECK(repairs BETWEEN 0 AND 2), digest TEXT NOT NULL,
    PRIMARY KEY(project_key, request_id)
);
CREATE INDEX IF NOT EXISTS idx_acceptance_budget ON acceptance_intents(project_key,goal_id,step_key);

CREATE TABLE IF NOT EXISTS acceptance_settlements (
    sequence INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    root TEXT NOT NULL, task_id TEXT NOT NULL, organ_id TEXT NOT NULL, task_type TEXT NOT NULL,
    outcome TEXT NOT NULL, corrected INTEGER NOT NULL DEFAULT 0, state_json TEXT NOT NULL,
    UNIQUE(project_key,root)
);
CREATE INDEX IF NOT EXISTS idx_assessment_session ON acceptance_settlements(session_id);

CREATE TABLE IF NOT EXISTS acceptance_checks (
    sequence INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    root TEXT NOT NULL, organ_id TEXT NOT NULL, task_type TEXT NOT NULL,
    item TEXT NOT NULL, status TEXT NOT NULL, UNIQUE(project_key,root,item)
);
CREATE INDEX IF NOT EXISTS idx_acceptance_profile
    ON acceptance_checks(project_key,organ_id,task_type,item,sequence DESC);

CREATE TABLE IF NOT EXISTS report_preferences (
    id TEXT PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    scope TEXT NOT NULL, root TEXT NOT NULL, unit TEXT NOT NULL CHECK(unit IN ('元','万元')),
    state TEXT NOT NULL CHECK(state IN ('active','paused','revoked')), created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS report_preference_active ON report_preferences(project_key,scope)
    WHERE state IN ('active','paused');

CREATE TABLE IF NOT EXISTS report_feedback (
    operation TEXT PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    root TEXT NOT NULL, action TEXT NOT NULL, unit TEXT NOT NULL, fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL, round_id TEXT
);
CREATE INDEX IF NOT EXISTS feedback_by_source ON report_feedback(project_key,session_id,root);
CREATE TABLE IF NOT EXISTS model_calls (
    call_id TEXT PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL, request_id TEXT NOT NULL, role TEXT NOT NULL, model TEXT NOT NULL,
    reserved INTEGER NOT NULL, started REAL NOT NULL, elapsed_ms INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cached INTEGER, total INTEGER,
    rate_version TEXT, cost_micros INTEGER
);
CREATE INDEX IF NOT EXISTS calls_in_goal ON model_calls(project_key,goal_id,request_id);


CREATE TABLE IF NOT EXISTS method_bindings (
    id TEXT PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    origin TEXT NOT NULL, metric TEXT NOT NULL, version TEXT NOT NULL, mapping TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('approved','pending','revoked','disabled'))
);
CREATE INDEX IF NOT EXISTS methods_by_target ON method_bindings(project_key,session_id,metric,state);
CREATE TABLE IF NOT EXISTS method_grants (
    signature TEXT PRIMARY KEY, method_id TEXT NOT NULL REFERENCES method_bindings(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE, expires REAL NOT NULL
);


CREATE TABLE IF NOT EXISTS operation_receipts (
    project_key TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    operation TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT,
    PRIMARY KEY(project_key,session_id,operation)
);
CREATE TABLE IF NOT EXISTS goal_dependencies (
    project_key TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL, revision INTEGER NOT NULL, dependencies TEXT NOT NULL,
    PRIMARY KEY(project_key,session_id,goal_id,revision)
);

CREATE TABLE IF NOT EXISTS decision_events (
    sequence INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES workspace_sessions(session_id) ON DELETE CASCADE,
    generation TEXT NOT NULL, kind TEXT NOT NULL, event_key TEXT NOT NULL, payload TEXT NOT NULL,
    UNIQUE(project_key,session_id,generation,kind,event_key)
);
CREATE INDEX IF NOT EXISTS decision_scope ON decision_events(project_key, session_id, generation, kind, sequence);
CREATE INDEX IF NOT EXISTS decision_run ON decision_events(project_key,session_id,json_extract(payload,'$.run_id'))
    WHERE kind='preview';

-- Projection only. Deleting a session or a dependent also deletes its incoming edges.
CREATE TABLE IF NOT EXISTS decision_dependencies (
    project_key TEXT NOT NULL, session_id TEXT NOT NULL, generation TEXT NOT NULL,
    source TEXT NOT NULL, kind TEXT NOT NULL, event_key TEXT NOT NULL,
    PRIMARY KEY(project_key, session_id, generation, source, kind, event_key),
    FOREIGN KEY(project_key, session_id, generation, kind, event_key)
        REFERENCES decision_events(project_key, session_id, generation, kind, event_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS decision_dependency_reverse
    ON decision_dependencies(project_key,session_id,generation,kind,event_key);


-- Some deployed connections were opened with foreign_keys disabled.
CREATE TRIGGER IF NOT EXISTS decision_forget_edges AFTER DELETE ON decision_events
BEGIN
    DELETE FROM decision_dependencies
    WHERE project_key=OLD.project_key AND session_id=OLD.session_id AND generation=OLD.generation
      AND kind=OLD.kind AND event_key=OLD.event_key;
END;
