PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tg_bots (
  id INTEGER PRIMARY KEY,
  bot_ref TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL,
  token_hint TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tg_webhook_snapshots (
  id INTEGER PRIMARY KEY,
  bot_id INTEGER NOT NULL,
  url TEXT,
  has_custom_certificate INTEGER NOT NULL DEFAULT 0,
  pending_update_count INTEGER NOT NULL DEFAULT 0,
  last_error_date TEXT,
  last_error_message TEXT,
  max_connections INTEGER,
  ip_address TEXT,
  allowed_updates TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  FOREIGN KEY (bot_id) REFERENCES tg_bots(id)
);
CREATE INDEX IF NOT EXISTS ix_tg_webhook_snapshots_bot_id_captured_at
  ON tg_webhook_snapshots(bot_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS tg_updates (
  id INTEGER PRIMARY KEY,
  bot_id INTEGER NOT NULL,
  update_id INTEGER,
  ref TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL,
  update_type TEXT NOT NULL,
  status TEXT NOT NULL,
  chat_id INTEGER,
  message_id INTEGER,
  raw_update TEXT NOT NULL,
  received_at TEXT NOT NULL,
  processed_at TEXT,
  error TEXT,
  FOREIGN KEY (bot_id) REFERENCES tg_bots(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_tg_updates_bot_update_id ON tg_updates(bot_id, update_id);
CREATE INDEX IF NOT EXISTS ix_tg_updates_status ON tg_updates(status);
CREATE INDEX IF NOT EXISTS ix_tg_updates_type ON tg_updates(update_type);
CREATE INDEX IF NOT EXISTS ix_tg_updates_chat_id ON tg_updates(chat_id);
CREATE INDEX IF NOT EXISTS ix_tg_updates_received_at ON tg_updates(received_at DESC);

CREATE TABLE IF NOT EXISTS tg_chats (
  chat_id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  type TEXT NOT NULL,
  title TEXT,
  username TEXT,
  first_name TEXT,
  last_name TEXT,
  is_forum INTEGER NOT NULL DEFAULT 0,
  is_direct_messages INTEGER NOT NULL DEFAULT 0,
  raw_chat TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tg_chats_type ON tg_chats(type);
CREATE INDEX IF NOT EXISTS ix_tg_chats_title ON tg_chats(title);
CREATE INDEX IF NOT EXISTS ix_tg_chats_username ON tg_chats(username);
CREATE INDEX IF NOT EXISTS ix_tg_chats_last_seen_at ON tg_chats(last_seen_at DESC);

CREATE TABLE IF NOT EXISTS tg_users (
  user_id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  is_bot INTEGER NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT,
  username TEXT,
  language_code TEXT,
  raw_user TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tg_users_username ON tg_users(username);
CREATE INDEX IF NOT EXISTS ix_tg_users_last_seen_at ON tg_users(last_seen_at DESC);

CREATE TABLE IF NOT EXISTS tg_messages (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  update_row_id INTEGER,
  kind TEXT NOT NULL,
  date_ts TEXT,
  edit_date_ts TEXT,
  from_user_id INTEGER,
  sender_chat_id INTEGER,
  author_signature TEXT,
  text TEXT,
  caption TEXT,
  media_kind TEXT,
  file_id TEXT,
  file_unique_id TEXT,
  thread_id INTEGER,
  reply_to_ref TEXT,
  external_reply_json TEXT,
  forward_origin_json TEXT,
  is_outbound INTEGER NOT NULL DEFAULT 0,
  raw_message TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (chat_id) REFERENCES tg_chats(chat_id),
  FOREIGN KEY (from_user_id) REFERENCES tg_users(user_id),
  FOREIGN KEY (update_row_id) REFERENCES tg_updates(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_tg_messages_chat_message ON tg_messages(chat_id, message_id);
CREATE INDEX IF NOT EXISTS ix_tg_messages_chat_id_date ON tg_messages(chat_id, date_ts DESC);
CREATE INDEX IF NOT EXISTS ix_tg_messages_from_user_id ON tg_messages(from_user_id);
CREATE INDEX IF NOT EXISTS ix_tg_messages_kind ON tg_messages(kind);
CREATE INDEX IF NOT EXISTS ix_tg_messages_reply_to_ref ON tg_messages(reply_to_ref);
CREATE INDEX IF NOT EXISTS ix_tg_messages_thread_id ON tg_messages(thread_id);
CREATE INDEX IF NOT EXISTS ix_tg_messages_media_kind ON tg_messages(media_kind);

CREATE TABLE IF NOT EXISTS tg_message_entities (
  id INTEGER PRIMARY KEY,
  message_ref TEXT NOT NULL,
  part TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  offset INTEGER NOT NULL,
  length INTEGER NOT NULL,
  url TEXT,
  language TEXT,
  custom_emoji_id TEXT,
  user_id INTEGER,
  raw_entity TEXT NOT NULL,
  FOREIGN KEY (message_ref) REFERENCES tg_messages(ref)
);
CREATE INDEX IF NOT EXISTS ix_tg_message_entities_message_ref ON tg_message_entities(message_ref);
CREATE INDEX IF NOT EXISTS ix_tg_message_entities_type ON tg_message_entities(entity_type);

CREATE TABLE IF NOT EXISTS tg_message_media (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  message_ref TEXT NOT NULL,
  media_kind TEXT NOT NULL,
  ordinal INTEGER NOT NULL DEFAULT 0,
  telegram_file_id TEXT,
  telegram_file_unique_id TEXT,
  file_name TEXT,
  mime_type TEXT,
  size_bytes INTEGER,
  width INTEGER,
  height INTEGER,
  duration_seconds INTEGER,
  storage_mode TEXT NOT NULL DEFAULT 'skip',
  download_status TEXT NOT NULL DEFAULT 'pending',
  local_path TEXT,
  content_blob BLOB,
  download_error TEXT,
  raw_media TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (message_ref) REFERENCES tg_messages(ref)
);
CREATE INDEX IF NOT EXISTS ix_tg_message_media_message_ref ON tg_message_media(message_ref);
CREATE INDEX IF NOT EXISTS ix_tg_message_media_kind ON tg_message_media(media_kind);
CREATE INDEX IF NOT EXISTS ix_tg_message_media_status ON tg_message_media(download_status);

CREATE TABLE IF NOT EXISTS tg_callback_queries (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  callback_query_id TEXT NOT NULL UNIQUE,
  update_row_id INTEGER NOT NULL,
  from_user_id INTEGER,
  chat_instance TEXT,
  message_ref TEXT,
  inline_message_id TEXT,
  data TEXT,
  game_short_name TEXT,
  answered INTEGER NOT NULL DEFAULT 0,
  answered_at TEXT,
  raw_callback TEXT NOT NULL,
  received_at TEXT NOT NULL,
  FOREIGN KEY (update_row_id) REFERENCES tg_updates(id),
  FOREIGN KEY (from_user_id) REFERENCES tg_users(user_id),
  FOREIGN KEY (message_ref) REFERENCES tg_messages(ref)
);
CREATE INDEX IF NOT EXISTS ix_tg_callback_queries_message_ref ON tg_callback_queries(message_ref);
CREATE INDEX IF NOT EXISTS ix_tg_callback_queries_from_user_id ON tg_callback_queries(from_user_id);
CREATE INDEX IF NOT EXISTS ix_tg_callback_queries_answered ON tg_callback_queries(answered);

CREATE TABLE IF NOT EXISTS tg_message_reactions (
  id INTEGER PRIMARY KEY,
  update_row_id INTEGER NOT NULL,
  message_ref TEXT NOT NULL,
  actor_user_id INTEGER,
  actor_chat_id INTEGER,
  date_ts TEXT NOT NULL,
  old_reaction TEXT NOT NULL,
  new_reaction TEXT NOT NULL,
  raw_reaction TEXT NOT NULL,
  FOREIGN KEY (update_row_id) REFERENCES tg_updates(id),
  FOREIGN KEY (message_ref) REFERENCES tg_messages(ref)
);
CREATE INDEX IF NOT EXISTS ix_tg_message_reactions_message_ref ON tg_message_reactions(message_ref);
CREATE INDEX IF NOT EXISTS ix_tg_message_reactions_date_ts ON tg_message_reactions(date_ts DESC);

CREATE TABLE IF NOT EXISTS tg_actions (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  bot_id INTEGER NOT NULL,
  action_kind TEXT NOT NULL,
  subject_ref TEXT,
  request TEXT NOT NULL,
  response TEXT,
  ok INTEGER,
  error TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT,
  FOREIGN KEY (bot_id) REFERENCES tg_bots(id)
);
CREATE INDEX IF NOT EXISTS ix_tg_actions_subject_ref ON tg_actions(subject_ref);
CREATE INDEX IF NOT EXISTS ix_tg_actions_kind ON tg_actions(action_kind);
CREATE INDEX IF NOT EXISTS ix_tg_actions_created_at ON tg_actions(created_at DESC);

CREATE TABLE IF NOT EXISTS tg_poll_schedules (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  enabled INTEGER NOT NULL DEFAULT 1,
  interval_seconds INTEGER NOT NULL,
  timeout_seconds INTEGER NOT NULL DEFAULT 20,
  limit_count INTEGER NOT NULL DEFAULT 100,
  allowed_updates TEXT NOT NULL,
  hook_names TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'poll',
  last_offset INTEGER,
  last_run_at TEXT,
  next_run_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tg_poll_schedules_enabled_next_run ON tg_poll_schedules(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS tg_poll_schedule_claims (
  schedule_name TEXT PRIMARY KEY,
  owner_token TEXT NOT NULL,
  lease_expires_at TEXT NOT NULL,
  claimed_at TEXT NOT NULL,
  FOREIGN KEY (schedule_name) REFERENCES tg_poll_schedules(name) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_tg_poll_schedule_claims_lease
  ON tg_poll_schedule_claims(lease_expires_at);

CREATE TABLE IF NOT EXISTS tg_poll_runs (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,
  schedule_name TEXT,
  ok INTEGER NOT NULL,
  update_refs TEXT NOT NULL,
  processed_count INTEGER NOT NULL DEFAULT 0,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS ix_tg_poll_runs_schedule_name ON tg_poll_runs(schedule_name);
CREATE INDEX IF NOT EXISTS ix_tg_poll_runs_started_at ON tg_poll_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS tg_route_executions (
  id INTEGER PRIMARY KEY,
  tg_update_row_id INTEGER,
  subject_ref TEXT,
  event_kind TEXT,
  matched_routes TEXT NOT NULL,
  overall_status TEXT NOT NULL,
  error TEXT,
  received_at TEXT NOT NULL,
  source TEXT,
  raw_update TEXT NOT NULL,
  FOREIGN KEY (tg_update_row_id) REFERENCES tg_updates(id)
);
CREATE INDEX IF NOT EXISTS ix_tg_route_executions_tg_update_row_id ON tg_route_executions(tg_update_row_id);
CREATE INDEX IF NOT EXISTS ix_tg_route_executions_subject_ref ON tg_route_executions(subject_ref);
CREATE INDEX IF NOT EXISTS ix_tg_route_executions_received_at ON tg_route_executions(received_at DESC);

CREATE TABLE IF NOT EXISTS tg_handler_executions (
  id INTEGER PRIMARY KEY,
  route_execution_id INTEGER NOT NULL,
  route_name TEXT NOT NULL,
  handler_name TEXT NOT NULL,
  ok INTEGER NOT NULL,
  result TEXT,
  error TEXT,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  duration_ms INTEGER,
  FOREIGN KEY(route_execution_id) REFERENCES tg_route_executions(id)
);
CREATE INDEX IF NOT EXISTS ix_tg_handler_executions_route_execution_id ON tg_handler_executions(route_execution_id);
CREATE INDEX IF NOT EXISTS ix_tg_handler_executions_handler_name ON tg_handler_executions(handler_name);
CREATE INDEX IF NOT EXISTS ix_tg_handler_executions_ok ON tg_handler_executions(ok);

CREATE TABLE IF NOT EXISTS tg_legacy_imports (
  source_kind TEXT NOT NULL,
  source_id INTEGER NOT NULL,
  target_kind TEXT NOT NULL,
  target_id INTEGER,
  imported_at TEXT NOT NULL,
  PRIMARY KEY (source_kind, source_id)
);
CREATE INDEX IF NOT EXISTS ix_tg_legacy_imports_target
  ON tg_legacy_imports(target_kind, target_id);
