-- Folder imports (books read from a folder on this computer) and the files seen in them, so that running the same
-- import again skips what was already done without reading those files again.

CREATE TABLE folder_imports (
  id         TEXT PRIMARY KEY,
  path       TEXT NOT NULL,
  recursive  INTEGER NOT NULL DEFAULT 1,
  mode       TEXT NOT NULL,              -- reference | copy
  privacy    TEXT,
  project    TEXT,
  origin     TEXT NOT NULL,              -- cli (this computer's owner) | api (a paired device: folder allow-list)
  again      INTEGER NOT NULL DEFAULT 0, -- also look at files seen before
  status     TEXT NOT NULL,              -- queued | scanning | done | failed | cancelled
  found      INTEGER NOT NULL DEFAULT 0,
  added      INTEGER NOT NULL DEFAULT 0,
  duplicates INTEGER NOT NULL DEFAULT 0,
  skipped    INTEGER NOT NULL DEFAULT 0,
  failed     INTEGER NOT NULL DEFAULT 0,
  errors     TEXT,                       -- JSON list of {file, error}, the first few only
  message    TEXT,
  task_id    TEXT,
  created    TEXT NOT NULL,
  updated    TEXT NOT NULL,
  finished   TEXT
);
CREATE INDEX idx_folder_imports_created ON folder_imports(created);

CREATE TABLE seen_files (
  path     TEXT PRIMARY KEY,
  size     INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  sha256   TEXT,
  doc_id   TEXT,
  job      TEXT,                         -- the folder import that last dealt with this file
  outcome  TEXT NOT NULL,                -- added | duplicate | failed
  detail   TEXT,
  seen     TEXT NOT NULL
);
