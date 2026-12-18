CREATE TABLE IF NOT EXISTS neurons (
    neuron_id TEXT PRIMARY KEY,
    neuron_type TEXT NOT NULL,
    title TEXT NOT NULL,
    trigger_cues_json TEXT NOT NULL,
    core_summary TEXT NOT NULL,
    doc_path TEXT,
    topic_key TEXT,
    activation_count INTEGER NOT NULL DEFAULT 0,
    last_activated_at TEXT,
    embedding_blob BLOB,
    retired_at TEXT,
    habit_origin TEXT NOT NULL DEFAULT 'unknown'
);

CREATE TABLE IF NOT EXISTS prospective_intentions (
    intention_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    trigger_cues_json TEXT NOT NULL,
    condition_summary TEXT NOT NULL,
    source_topic_id TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    priority REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'active',
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prospective_active
    ON prospective_intentions(status, session_id, expires_at);

CREATE TABLE IF NOT EXISTS observation_journal (
    observation_id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    session_id TEXT,
    raw_ref TEXT,
    salience_score REAL NOT NULL,
    threshold REAL NOT NULL,
    drop_reason TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL,
    action TEXT,
    decision_json TEXT NOT NULL DEFAULT '{}',
    gate_json TEXT NOT NULL DEFAULT '{}',
    evidence TEXT NOT NULL DEFAULT '',
    feedback TEXT,
    approval_state TEXT,
    notice_delivered INTEGER NOT NULL DEFAULT 0,
    appraisal_at REAL,
    reappraisal_at REAL,
    created_at TEXT NOT NULL,
    recorded_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_fingerprint_time ON observation_journal(fingerprint, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_obs_source_time ON observation_journal(source_kind, source_id, session_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_obs_recorded_time ON observation_journal(recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_obs_appraisals ON observation_journal(appraisal_at) WHERE appraisal_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_obs_reappraisals ON observation_journal(reappraisal_at) WHERE reappraisal_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS attention_thresholds (
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    threshold REAL NOT NULL DEFAULT 0.55,
    cooldown_sec INTEGER NOT NULL DEFAULT 1800,
    muted INTEGER NOT NULL DEFAULT 0,
    helpful_count INTEGER NOT NULL DEFAULT 0,
    dismissed_count INTEGER NOT NULL DEFAULT 0,
    last_triggered_at REAL,
    mode TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_kind, source_id)
);

CREATE INDEX IF NOT EXISTS idx_neurons_topic_key ON neurons(topic_key);
CREATE INDEX IF NOT EXISTS idx_neurons_habit_summary ON neurons(core_summary) WHERE neuron_type = 'habit';

CREATE TABLE IF NOT EXISTS neuron_search_rows (
    search_id INTEGER PRIMARY KEY,
    neuron_id TEXT NOT NULL UNIQUE REFERENCES neurons(neuron_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS neurons_fts USING fts5(
    search_tokens,
    single_cues,
    cluster_tokens
);

CREATE TABLE IF NOT EXISTS neuron_dendrite_cues (
    cue_length INTEGER NOT NULL,
    cue TEXT NOT NULL,
    neuron_id TEXT NOT NULL REFERENCES neurons(neuron_id),
    PRIMARY KEY (cue_length, cue, neuron_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_dendrite_cues_neuron ON neuron_dendrite_cues(neuron_id);

CREATE TABLE IF NOT EXISTS sleep_checkpoint (
    checkpoint_id INTEGER PRIMARY KEY CHECK (checkpoint_id = 1),
    batch_key TEXT NOT NULL,
    habit_ids_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS peer_outcomes (
    peer_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
    PRIMARY KEY (peer_id, observation_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS synapses (
    edge_id TEXT PRIMARY KEY,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 0.55,
    status TEXT NOT NULL DEFAULT 'trial',
    success_streak INTEGER NOT NULL DEFAULT 0,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    last_fired_at TEXT,
    last_decay_night TEXT,
    FOREIGN KEY (from_id) REFERENCES neurons(neuron_id),
    FOREIGN KEY (to_id) REFERENCES neurons(neuron_id)
);

CREATE INDEX IF NOT EXISTS idx_synapses_endpoints ON synapses(from_id, to_id);
CREATE INDEX IF NOT EXISTS idx_synapses_to_id ON synapses(to_id);

CREATE INDEX IF NOT EXISTS idx_synapses_live_from
    ON synapses(from_id, weight DESC, edge_id)
    WHERE status != 'expired' AND valid_until IS NULL;

CREATE INDEX IF NOT EXISTS idx_synapses_live_to
    ON synapses(to_id, weight DESC, edge_id)
    WHERE status != 'expired' AND valid_until IS NULL;

CREATE TABLE IF NOT EXISTS limb_plans (
    plan_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS limb_step_states (
    plan_id TEXT NOT NULL REFERENCES limb_plans(plan_id),
    step_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    PRIMARY KEY (plan_id, step_id)
);
CREATE TABLE IF NOT EXISTS limb_plan_notes (
    seq INTEGER PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES limb_plans(plan_id),
    organ_id TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_limb_plan_notes ON limb_plan_notes(plan_id, seq);

CREATE TABLE IF NOT EXISTS organ_execution_records (
    sequence INTEGER PRIMARY KEY,
    record_id TEXT NOT NULL UNIQUE,
    organ_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    processed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_organ_execution_pending ON organ_execution_records(sequence) WHERE processed_at IS NULL;

CREATE TABLE IF NOT EXISTS organ_profile_locks (
    organ_id TEXT PRIMARY KEY,
    locked INTEGER NOT NULL,
    manual_tag TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_organ_profile_preference ON organ_profile_locks(manual_tag, updated_at DESC) WHERE locked = 1;
CREATE TABLE IF NOT EXISTS organ_preferences (
    tag TEXT PRIMARY KEY,
    organ_id TEXT NOT NULL,
    edge_id TEXT NOT NULL
);
INSERT OR IGNORE INTO organ_preferences(tag, organ_id, edge_id)
    SELECT locks.manual_tag, locks.organ_id, edge.edge_id
    FROM organ_profile_locks AS locks
    JOIN synapses AS edge ON edge.edge_id = 'cli_preferred:' || locks.manual_tag || ':' || locks.organ_id
    WHERE locks.locked = 1 AND edge.status = 'active' AND edge.valid_until IS NULL
    ORDER BY locks.updated_at DESC, locks.rowid DESC;

CREATE TABLE IF NOT EXISTS organ_skill_revisions (
    organ_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organ_outcome_stats (
    organ_id TEXT NOT NULL,
    tag TEXT NOT NULL,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (organ_id, tag)
);
CREATE TABLE IF NOT EXISTS organ_combo_stats (
    combo_id TEXT PRIMARY KEY,
    streak INTEGER NOT NULL,
    total_successes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS organ_evolution_log (
    seq INTEGER PRIMARY KEY,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dynamic_organs (
    organ_id TEXT PRIMARY KEY,
    topic_key TEXT NOT NULL,
    display_name TEXT NOT NULL,
    origin TEXT NOT NULL,
    capability_profile TEXT NOT NULL,
    trigger_cues_json TEXT NOT NULL,
    core_summary TEXT NOT NULL,
    skill_doc_path TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL,
    runtime_backend TEXT NOT NULL,
    status TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL,
    success_streak INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    total_passed INTEGER NOT NULL DEFAULT 0,
    total_failed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    last_decay_night TEXT,
    retired_at TEXT,
    retired_reason TEXT,
    dormant_at TEXT,
    config_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_dynamic_organs_status ON dynamic_organs(status);
CREATE INDEX IF NOT EXISTS idx_dynamic_organs_topic ON dynamic_organs(topic_key);


CREATE TABLE IF NOT EXISTS dynamic_organ_outcomes (
    root_task_id TEXT NOT NULL,
    organ_id TEXT NOT NULL REFERENCES dynamic_organs(organ_id),
    success INTEGER NOT NULL CHECK (success IN (0, 1)),
    followup_round INTEGER NOT NULL,
    spinal_violation INTEGER NOT NULL CHECK (spinal_violation IN (0, 1)),
    observed_at TEXT NOT NULL,
    credited_weight REAL NOT NULL,
    memory_lesson TEXT,
    memory_processed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (organ_id, root_task_id)
) WITHOUT ROWID;

-- experience.ensure_schema creates or migrates habit_feedback in one transaction.
-- User reviews are independent of the original, immutable execution evidence.
CREATE TABLE IF NOT EXISTS habit_reviews (
    project_key TEXT NOT NULL,
    root_task_id TEXT NOT NULL,
    habit_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('accepted','corrected')),
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (project_key, root_task_id, habit_id)
) WITHOUT ROWID;
