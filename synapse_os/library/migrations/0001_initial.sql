-- The library database (home/library/library.db): the pages of large documents, searchable one by one.
-- Everything here is DERIVED from the original files (and can be rebuilt with `synapse library reindex`); the
-- vault holds one note per book. Upload sessions are temporary bookkeeping.
CREATE TABLE docs (
  seq           INTEGER PRIMARY KEY AUTOINCREMENT,
  id            TEXT NOT NULL UNIQUE,
  sha256        TEXT,
  kind          TEXT NOT NULL,
  original_name TEXT NOT NULL,
  stored        TEXT NOT NULL,
  size          INTEGER NOT NULL DEFAULT 0,
  title         TEXT,
  authors       TEXT,
  year          INTEGER,
  publisher     TEXT,
  isbn          TEXT,
  doi           TEXT,
  license       TEXT,
  language      TEXT,
  details       TEXT,
  citation      TEXT,
  privacy       TEXT NOT NULL,
  project       TEXT,
  status        TEXT NOT NULL,
  error         TEXT,
  pages         INTEGER NOT NULL DEFAULT 0,
  labels        TEXT,
  next_page     INTEGER NOT NULL DEFAULT 0,
  pages_empty   INTEGER NOT NULL DEFAULT 0,
  pages_failed  INTEGER NOT NULL DEFAULT 0,
  pages_ocr     INTEGER NOT NULL DEFAULT 0,
  chars         INTEGER NOT NULL DEFAULT 0,
  passages      INTEGER NOT NULL DEFAULT 0,
  note_id       TEXT,
  task_id       TEXT,
  source        TEXT,
  rate_pps      REAL,
  eta_seconds   REAL,
  sensitive     TEXT,
  created       TEXT NOT NULL,
  started       TEXT,
  finished      TEXT,
  updated       TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_docs_sha ON docs(sha256) WHERE sha256 IS NOT NULL;
CREATE INDEX idx_docs_status ON docs(status);
CREATE INDEX idx_docs_note ON docs(note_id);

CREATE TABLE sections (
  doc_seq    INTEGER NOT NULL REFERENCES docs(seq) ON DELETE CASCADE,
  ord        INTEGER NOT NULL,
  title      TEXT NOT NULL,
  level      INTEGER NOT NULL DEFAULT 0,
  start_page INTEGER NOT NULL,
  end_page   INTEGER NOT NULL,
  PRIMARY KEY (doc_seq, ord)
) WITHOUT ROWID;

CREATE TABLE page_issues (
  doc_seq INTEGER NOT NULL REFERENCES docs(seq) ON DELETE CASCADE,
  page    INTEGER NOT NULL,
  status  TEXT NOT NULL,
  detail  TEXT,
  PRIMARY KEY (doc_seq, page)
) WITHOUT ROWID;

-- One row per stretch of a page; rowid = doc seq * 10^9 + page * 10^3 + part.
CREATE VIRTUAL TABLE passages USING fts5(
  text,
  tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE uploads (
  id          TEXT PRIMARY KEY,
  device      TEXT,
  filename    TEXT NOT NULL,
  size        INTEGER NOT NULL,
  received    INTEGER NOT NULL DEFAULT 0,
  chunk_size  INTEGER NOT NULL,
  fingerprint TEXT,
  sha256      TEXT,
  status      TEXT NOT NULL,
  options     TEXT,
  doc_id      TEXT,
  error       TEXT,
  created     TEXT NOT NULL,
  updated     TEXT NOT NULL,
  expires     TEXT NOT NULL
);
CREATE INDEX idx_uploads_device ON uploads(device, status);
