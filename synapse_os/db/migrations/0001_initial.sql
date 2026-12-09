-- SYNAPSE schema v1
-- Two kinds of tables live here:
--   DERIVED  tables are rebuilt from the Obsidian vault by `synapse rebuild` (the vault is the truth).
--   PRIMARY  tables hold operational records that do not exist in the vault (devices, logs, usage...).

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- ======================================================================= DERIVED
CREATE TABLE notes (
  id          TEXT PRIMARY KEY,
  path        TEXT NOT NULL UNIQUE,
  title       TEXT NOT NULL,
  type        TEXT NOT NULL DEFAULT 'note',
  domain      TEXT,
  domains     TEXT NOT NULL DEFAULT '[]',
  tags        TEXT NOT NULL DEFAULT '[]',
  aliases     TEXT NOT NULL DEFAULT '[]',
  status      TEXT,
  evidence    TEXT,
  privacy     TEXT NOT NULL DEFAULT 'personal',
  importance  INTEGER,
  summary     TEXT,
  origin      TEXT,
  projects    TEXT NOT NULL DEFAULT '[]',
  created     TEXT,
  updated     TEXT,
  mtime       REAL,
  size        INTEGER,
  hash        TEXT,
  word_count  INTEGER NOT NULL DEFAULT 0,
  has_id      INTEGER NOT NULL DEFAULT 0,
  managed     INTEGER NOT NULL DEFAULT 0,
  frontmatter TEXT NOT NULL DEFAULT '{}',
  parse_error TEXT,
  indexed_at  TEXT
);
CREATE INDEX idx_notes_type ON notes(type);
CREATE INDEX idx_notes_domain ON notes(domain);
CREATE INDEX idx_notes_updated ON notes(updated);
CREATE INDEX idx_notes_created ON notes(created);

CREATE TABLE note_names (
  name    TEXT NOT NULL,
  note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  kind    TEXT NOT NULL,
  PRIMARY KEY (name, note_id)
);
CREATE INDEX idx_note_names_note ON note_names(note_id);

CREATE VIRTUAL TABLE notes_fts USING fts5(
  note_id UNINDEXED, title, aliases, tags, body,
  tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE chunks (
  id      TEXT PRIMARY KEY,
  note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  ord     INTEGER NOT NULL,
  heading TEXT,
  text    TEXT NOT NULL,
  hash    TEXT NOT NULL
);
CREATE INDEX idx_chunks_note ON chunks(note_id);
CREATE INDEX idx_chunks_hash ON chunks(hash);

CREATE TABLE links (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  src_id     TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  dst_id     TEXT,
  dst_name   TEXT NOT NULL,
  rel        TEXT NOT NULL,
  kind       TEXT NOT NULL,
  confidence REAL,
  evidence   TEXT,
  status     TEXT,
  sources    TEXT NOT NULL DEFAULT '[]',
  by         TEXT,
  line       INTEGER,
  attrs      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_links_src ON links(src_id);
CREATE INDEX idx_links_dst ON links(dst_id);
CREATE INDEX idx_links_dst_name ON links(dst_name);

CREATE TABLE claims (
  id         TEXT PRIMARY KEY,
  note_id    TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  block_id   TEXT,
  text       TEXT NOT NULL,
  status     TEXT,
  evidence   TEXT,
  confidence REAL,
  sources    TEXT NOT NULL DEFAULT '[]',
  by         TEXT,
  added      TEXT,
  line       INTEGER,
  attrs      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_claims_note ON claims(note_id);
CREATE VIRTUAL TABLE claims_fts USING fts5(
  claim_id UNINDEXED, text, tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE questions (
  id       TEXT PRIMARY KEY,
  note_id  TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  text     TEXT NOT NULL,
  answered INTEGER NOT NULL DEFAULT 0,
  line     INTEGER
);
CREATE INDEX idx_questions_note ON questions(note_id);

CREATE TABLE tasks (
  id      TEXT PRIMARY KEY,
  note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  text    TEXT NOT NULL,
  done    INTEGER NOT NULL DEFAULT 0,
  due     TEXT,
  line    INTEGER
);
CREATE INDEX idx_tasks_note ON tasks(note_id);

CREATE TABLE sources (
  id             TEXT PRIMARY KEY,
  note_id        TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  kind           TEXT,
  title          TEXT,
  authors        TEXT NOT NULL DEFAULT '[]',
  year           INTEGER,
  venue          TEXT,
  doi            TEXT,
  pmid           TEXT,
  pmcid          TEXT,
  arxiv          TEXT,
  nct            TEXT,
  url            TEXT,
  study_design   TEXT,
  evidence_level TEXT,
  peer_reviewed  INTEGER,
  retracted      INTEGER NOT NULL DEFAULT 0,
  verified       TEXT,
  retrieved      TEXT,
  provider       TEXT,
  cited_by       INTEGER,
  abstract       TEXT
);
CREATE INDEX idx_sources_doi ON sources(doi);
CREATE INDEX idx_sources_pmid ON sources(pmid);
CREATE INDEX idx_sources_arxiv ON sources(arxiv);

CREATE TABLE memories (
  id         TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  note_id    TEXT REFERENCES notes(id) ON DELETE CASCADE,
  ref        TEXT,
  text       TEXT NOT NULL,
  created    TEXT,
  updated    TEXT,
  confidence REAL,
  importance REAL,
  privacy    TEXT
);
CREATE INDEX idx_memories_kind ON memories(kind);
CREATE INDEX idx_memories_note ON memories(note_id);
CREATE VIRTUAL TABLE memories_fts USING fts5(
  memory_id UNINDEXED, text, tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE projects (
  id         TEXT PRIMARY KEY,
  note_id    TEXT REFERENCES notes(id) ON DELETE CASCADE,
  title      TEXT NOT NULL,
  status     TEXT,
  objectives TEXT NOT NULL DEFAULT '[]',
  updated    TEXT
);

CREATE TABLE flashcards (
  id          TEXT PRIMARY KEY,
  note_id     TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  front       TEXT NOT NULL,
  back        TEXT NOT NULL,
  due         TEXT,
  interval    INTEGER,
  ease        INTEGER,
  line        INTEGER,
  source_note TEXT
);
CREATE INDEX idx_flashcards_note ON flashcards(note_id);
CREATE INDEX idx_flashcards_due ON flashcards(due);

-- ======================================================================= PRIMARY
CREATE TABLE embedding_cache (
  text_hash TEXT NOT NULL,
  model     TEXT NOT NULL,
  dim       INTEGER NOT NULL,
  vector    BLOB NOT NULL,
  created   TEXT,
  PRIMARY KEY (text_hash, model)
);

CREATE TABLE conversations (
  id         TEXT PRIMARY KEY,
  title      TEXT,
  created    TEXT NOT NULL,
  updated    TEXT NOT NULL,
  agent      TEXT,
  mode       TEXT,
  private    INTEGER NOT NULL DEFAULT 0,
  note_path  TEXT,
  note_id    TEXT,
  project_id TEXT,
  summary    TEXT,
  archived   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_conversations_updated ON conversations(updated);

CREATE TABLE messages (
  id              TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role            TEXT NOT NULL,
  content         TEXT NOT NULL,
  created         TEXT NOT NULL,
  agent           TEXT,
  provider        TEXT,
  model           TEXT,
  meta            TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_messages_conv ON messages(conversation_id, created);
CREATE VIRTUAL TABLE messages_fts USING fts5(
  message_id UNINDEXED, conversation_id UNINDEXED, content,
  tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE research_sessions (
  id              TEXT PRIMARY KEY,
  question        TEXT NOT NULL,
  mode            TEXT NOT NULL,
  status          TEXT NOT NULL,
  created         TEXT NOT NULL,
  finished        TEXT,
  conversation_id TEXT,
  note_path       TEXT,
  note_id         TEXT,
  private         INTEGER NOT NULL DEFAULT 0,
  summary         TEXT,
  data            TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_research_created ON research_sessions(created);

CREATE TABLE transmissions (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TEXT NOT NULL,
  channel     TEXT NOT NULL,
  destination TEXT NOT NULL,
  purpose     TEXT,
  summary     TEXT,
  bytes_out   INTEGER,
  allowed     INTEGER NOT NULL,
  reason      TEXT
);
CREATE INDEX idx_transmissions_ts ON transmissions(ts);

CREATE TABLE provider_usage (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  ts             TEXT NOT NULL,
  provider       TEXT NOT NULL,
  model          TEXT,
  task           TEXT,
  input_tokens   INTEGER,
  output_tokens  INTEGER,
  cost_usd       REAL NOT NULL DEFAULT 0,
  equiv_cost_usd REAL NOT NULL DEFAULT 0,
  billable       INTEGER NOT NULL DEFAULT 0,
  ok             INTEGER NOT NULL DEFAULT 1,
  error          TEXT,
  duration_ms    INTEGER
);
CREATE INDEX idx_usage_ts ON provider_usage(ts);

CREATE TABLE discoveries (
  id          TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  title       TEXT NOT NULL,
  description TEXT,
  score       REAL,
  status      TEXT NOT NULL DEFAULT 'new',
  feedback    TEXT,
  created     TEXT NOT NULL,
  updated     TEXT,
  dedupe_key  TEXT UNIQUE,
  data        TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_discoveries_status ON discoveries(status);

CREATE TABLE interest_weights (
  key     TEXT PRIMARY KEY,
  weight  REAL NOT NULL DEFAULT 0,
  updated TEXT
);

CREATE TABLE review_items (
  id         TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  title      TEXT NOT NULL,
  detail     TEXT,
  status     TEXT NOT NULL DEFAULT 'open',
  created    TEXT NOT NULL,
  resolved   TEXT,
  resolution TEXT,
  dedupe_key TEXT UNIQUE,
  data       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_review_status ON review_items(status);

CREATE TABLE devices (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  scopes     TEXT NOT NULL,
  kind       TEXT,
  created    TEXT NOT NULL,
  last_seen  TEXT,
  last_ip    TEXT,
  user_agent TEXT,
  revoked    INTEGER NOT NULL DEFAULT 0,
  expires    TEXT
);

CREATE TABLE pairing_codes (
  code_hash TEXT PRIMARY KEY,
  kind      TEXT NOT NULL DEFAULT 'pair',
  created   TEXT NOT NULL,
  expires   TEXT NOT NULL,
  scopes    TEXT NOT NULL,
  label     TEXT,
  used      INTEGER NOT NULL DEFAULT 0,
  attempts  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE audit_log (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  ts     TEXT NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT,
  ok     INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX idx_audit_ts ON audit_log(ts);

CREATE TABLE ingested_files (
  id                TEXT PRIMARY KEY,
  sha256            TEXT NOT NULL UNIQUE,
  original_name     TEXT,
  stored_path       TEXT,
  note_id           TEXT,
  note_path         TEXT,
  mime              TEXT,
  size              INTEGER,
  ingested          TEXT NOT NULL,
  extractor_version TEXT,
  status            TEXT,
  privacy           TEXT,
  error             TEXT
);

CREATE TABLE jobs (
  id       TEXT PRIMARY KEY,
  kind     TEXT NOT NULL,
  status   TEXT NOT NULL,
  progress REAL NOT NULL DEFAULT 0,
  message  TEXT,
  created  TEXT NOT NULL,
  started  TEXT,
  finished TEXT,
  error    TEXT,
  result   TEXT NOT NULL DEFAULT '{}',
  params   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_jobs_created ON jobs(created);

CREATE TABLE learning_events (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        TEXT NOT NULL,
  kind      TEXT NOT NULL,
  note_id   TEXT,
  card_id   TEXT,
  score     REAL,
  max_score REAL,
  detail    TEXT
);
CREATE INDEX idx_learning_note ON learning_events(note_id);

CREATE TABLE layout_positions (
  node_id TEXT PRIMARY KEY,
  x       REAL,
  y       REAL,
  z       REAL,
  updated TEXT
);

CREATE TABLE http_cache (
  key     TEXT PRIMARY KEY,
  url     TEXT NOT NULL,
  status  INTEGER,
  headers TEXT,
  body    BLOB,
  fetched TEXT NOT NULL,
  expires TEXT
);

CREATE TABLE managed_hashes (
  note_id TEXT NOT NULL,
  part    TEXT NOT NULL,
  hash    TEXT NOT NULL,
  PRIMARY KEY (note_id, part)
);

CREATE TABLE ui_state (
  key     TEXT PRIMARY KEY,
  value   TEXT NOT NULL,
  updated TEXT
);

CREATE TABLE offline_queue (
  id        TEXT PRIMARY KEY,
  device_id TEXT,
  kind      TEXT NOT NULL,
  payload   TEXT NOT NULL,
  created   TEXT NOT NULL,
  status    TEXT NOT NULL DEFAULT 'queued',
  result    TEXT
);
