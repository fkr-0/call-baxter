CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  subject_ref TEXT,
  occurred_at TEXT NOT NULL,
  attrs_json TEXT NOT NULL,
  raw_ref TEXT,
  trace_id TEXT,
  cancel_propagation INTEGER NOT NULL DEFAULT 0,
  received_at TEXT NOT NULL,
  rule_set_fingerprint TEXT,
  policy_evaluator_version TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS ix_events_source ON events(source);

CREATE TABLE IF NOT EXISTS ingress_runs (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  ingress_name TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT,
  reingest_of TEXT
);
CREATE INDEX IF NOT EXISTS ix_ingress_runs_name ON ingress_runs(ingress_name);
CREATE INDEX IF NOT EXISTS ix_ingress_runs_status ON ingress_runs(status);
CREATE INDEX IF NOT EXISTS ix_ingress_runs_reingest_of ON ingress_runs(reingest_of);

CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  subject_ref TEXT,
  args_json TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT,
  event_ref TEXT,
  rule_id TEXT,
  action_chain_ref TEXT,
  rule_action_index INTEGER,
  execution_provenance_json TEXT,
  action_evidence_fingerprint_version TEXT,
  action_evidence_fingerprint TEXT,
  FOREIGN KEY (event_ref) REFERENCES events(ref) ON DELETE SET NULL,
  FOREIGN KEY (action_chain_ref) REFERENCES actions(ref) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_actions_kind ON actions(kind);
CREATE INDEX IF NOT EXISTS ix_actions_status ON actions(status);
CREATE INDEX IF NOT EXISTS ix_actions_event_ref ON actions(event_ref);
CREATE INDEX IF NOT EXISTS ix_actions_rule_id ON actions(rule_id);
CREATE INDEX IF NOT EXISTS ix_actions_action_chain_ref ON actions(action_chain_ref);

CREATE TABLE IF NOT EXISTS rule_rate_limits (
  rule_id TEXT NOT NULL,
  key_value TEXT NOT NULL,
  window_start TEXT NOT NULL,
  count INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (rule_id, key_value)
);
CREATE INDEX IF NOT EXISTS ix_rule_rate_limits_window_start
  ON rule_rate_limits(window_start);

CREATE TABLE IF NOT EXISTS rule_policy_outcomes (
  id INTEGER PRIMARY KEY,
  event_ref TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  outcome TEXT NOT NULL,
  details_json TEXT NOT NULL,
  decision_input_json TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (event_ref) REFERENCES events(ref) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_rule_policy_outcomes_event_ref
  ON rule_policy_outcomes(event_ref);
CREATE INDEX IF NOT EXISTS ix_rule_policy_outcomes_rule_id
  ON rule_policy_outcomes(rule_id);

CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  poller TEXT NOT NULL,
  interval_seconds INTEGER NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  config_json TEXT NOT NULL,
  last_run_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_schedules_enabled ON schedules(enabled);

CREATE TABLE IF NOT EXISTS schedule_claims (
  schedule_name TEXT PRIMARY KEY,
  owner_token TEXT NOT NULL,
  lease_expires_at TEXT NOT NULL,
  claimed_at TEXT NOT NULL,
  FOREIGN KEY (schedule_name) REFERENCES schedules(name) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_schedule_claims_lease_expires_at
  ON schedule_claims(lease_expires_at);

CREATE TABLE IF NOT EXISTS plugin_state (
  namespace TEXT NOT NULL,
  state_key TEXT NOT NULL,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (namespace, state_key)
);
