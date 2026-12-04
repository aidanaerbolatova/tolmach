CREATE TABLE hosts (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('local','ssh')),
  ssh_target  TEXT,
  env_label   TEXT CHECK (env_label IN ('prod','staging','dev')),
  ai_policy   TEXT NOT NULL DEFAULT 'auto' CHECK (ai_policy IN ('off','ask','auto')),
  notes       TEXT,
  created_at  TEXT NOT NULL
);

CREATE TABLE sessions (
  id             TEXT PRIMARY KEY,
  host_id        TEXT NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
  title          TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN ('live','ended')),
  last_cwd       TEXT,
  cols           INTEGER NOT NULL DEFAULT 80,
  rows           INTEGER NOT NULL DEFAULT 24,
  record         INTEGER NOT NULL DEFAULT 1,
  pinned         INTEGER NOT NULL DEFAULT 0,
  archived       INTEGER NOT NULL DEFAULT 0,
  log_size       INTEGER NOT NULL DEFAULT 0,
  created_at     TEXT NOT NULL,
  last_active_at TEXT NOT NULL
);

CREATE TABLE blocks (
  id            TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq           INTEGER NOT NULL,
  command       TEXT,
  origin        TEXT NOT NULL CHECK (origin IN ('user','ai')),
  detection     TEXT NOT NULL CHECK (detection IN ('osc133','heuristic')),
  cwd           TEXT,
  exit_code     INTEGER,
  fullscreen    INTEGER NOT NULL DEFAULT 0,
  log_start     INTEGER NOT NULL,
  log_end       INTEGER,
  output_text   TEXT,
  started_at    TEXT NOT NULL,
  finished_at   TEXT
);
CREATE INDEX blocks_session ON blocks(session_id, seq);

CREATE TABLE messages (
  id            TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq           INTEGER NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('user','assistant','tool')),
  content       TEXT NOT NULL,
  provider      TEXT,
  model         TEXT,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  cost_usd      REAL,
  created_at    TEXT NOT NULL
);
CREATE INDEX messages_session ON messages(session_id, seq);

CREATE TABLE proposals (
  id          TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  message_id  TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  command     TEXT NOT NULL,
  payload     TEXT NOT NULL,
  risk_model  TEXT NOT NULL,
  risk_final  TEXT NOT NULL,
  status      TEXT NOT NULL,
  block_id    TEXT
);

CREATE TABLE snippets (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  template    TEXT NOT NULL,
  description TEXT,
  host_id     TEXT REFERENCES hosts(id) ON DELETE CASCADE,
  created_at  TEXT NOT NULL
);

CREATE TABLE settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE VIRTUAL TABLE search_index USING fts5(
  kind, ref_id UNINDEXED, session_id UNINDEXED, text
);
