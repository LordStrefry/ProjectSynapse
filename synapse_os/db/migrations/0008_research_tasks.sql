-- 0008: NOCTURNE persistent research tasks and knowledge gaps.
-- These are PRIMARY tables (records found nowhere else); backups include them. Each task's findings are written to
-- the vault (a research note in "02 - Research"), so losing this table loses the queue, never the knowledge.
CREATE TABLE research_tasks (
  id                TEXT PRIMARY KEY,
  parent_id         TEXT REFERENCES research_tasks(id) ON DELETE CASCADE,
  root_id           TEXT,
  title             TEXT NOT NULL,
  request           TEXT NOT NULL,
  kind              TEXT NOT NULL,
  queue             TEXT NOT NULL,
  priority          INTEGER NOT NULL DEFAULT 50,
  state             TEXT NOT NULL,
  paused_state      TEXT,
  mode              TEXT,
  agent             TEXT,
  level             TEXT,
  project           TEXT,
  privacy           TEXT NOT NULL DEFAULT 'personal',
  scheduled_for     TEXT,
  recurrence        TEXT,
  depth             INTEGER NOT NULL DEFAULT 0,
  max_depth         INTEGER NOT NULL DEFAULT 2,
  attempts          INTEGER NOT NULL DEFAULT 0,
  max_attempts      INTEGER NOT NULL DEFAULT 3,
  interruptions     INTEGER NOT NULL DEFAULT 0,
  next_attempt      TEXT,
  last_error        TEXT,
  checkpoint        TEXT,
  progress          REAL NOT NULL DEFAULT 0,
  message           TEXT,
  origin            TEXT NOT NULL,
  origin_ref        TEXT,
  dedupe_key        TEXT,
  budget            TEXT,
  usage             TEXT,
  result            TEXT,
  note_id           TEXT,
  conversation_id   TEXT,
  requires_approval INTEGER NOT NULL DEFAULT 0,
  approval_reason   TEXT,
  approved          TEXT,
  lease_owner       TEXT,
  lease_expires     TEXT,
  runs              INTEGER NOT NULL DEFAULT 0,
  created           TEXT NOT NULL,
  updated           TEXT NOT NULL,
  started           TEXT,
  finished          TEXT,
  last_run          TEXT
);
CREATE INDEX idx_tasks_runnable ON research_tasks(state, queue, priority);
CREATE INDEX idx_tasks_parent ON research_tasks(parent_id);
CREATE INDEX idx_tasks_root ON research_tasks(root_id);
CREATE INDEX idx_tasks_dedupe ON research_tasks(dedupe_key);

CREATE TABLE research_task_deps (
  task_id    TEXT NOT NULL REFERENCES research_tasks(id) ON DELETE CASCADE,
  depends_on TEXT NOT NULL REFERENCES research_tasks(id) ON DELETE CASCADE,
  PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE research_task_events (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL REFERENCES research_tasks(id) ON DELETE CASCADE,
  ts      TEXT NOT NULL,
  kind    TEXT NOT NULL,
  state   TEXT,
  message TEXT,
  data    TEXT
);
CREATE INDEX idx_task_events_task ON research_task_events(task_id, id);
CREATE INDEX idx_task_events_ts ON research_task_events(ts);

-- What SYNAPSE does not know (vault-gap), what the literature it read does not adequately explain (literature-gap)
-- and what the literature itself says is unknown (open-question). These are different things and are kept apart.
CREATE TABLE knowledge_gaps (
  id          TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  topic       TEXT NOT NULL,
  key         TEXT NOT NULL UNIQUE,
  detail      TEXT,
  domain      TEXT,
  relevance   REAL NOT NULL DEFAULT 0,
  mentions    INTEGER NOT NULL DEFAULT 1,
  status      TEXT NOT NULL DEFAULT 'open',
  task_id     TEXT,
  origin_note TEXT,
  origin_task TEXT,
  evidence    TEXT,
  created     TEXT NOT NULL,
  updated     TEXT NOT NULL
);
CREATE INDEX idx_gaps_status ON knowledge_gaps(status, kind, relevance);
