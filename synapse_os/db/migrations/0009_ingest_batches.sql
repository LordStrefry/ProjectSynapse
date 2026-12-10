-- Bulk ingestion: one row per archive, folder or set of files added together, so a slower analysis pass can
-- follow the quick first pass. These are operational records (like jobs and research tasks); the notes they made
-- are in the vault. ingested_files.pass is 'quick' after the first pass and 'full' once the file was analysed.
CREATE TABLE ingest_batches (
  id       TEXT PRIMARY KEY,
  source   TEXT NOT NULL,
  kind     TEXT NOT NULL,
  status   TEXT NOT NULL DEFAULT 'open',
  created  TEXT NOT NULL,
  finished TEXT,
  actor    TEXT,
  privacy  TEXT,
  counts   TEXT NOT NULL DEFAULT '{}',
  items    TEXT NOT NULL DEFAULT '[]',
  task_id  TEXT
);
CREATE INDEX idx_ingest_batches_created ON ingest_batches(created);
ALTER TABLE ingested_files ADD COLUMN batch_id TEXT;
ALTER TABLE ingested_files ADD COLUMN pass TEXT;
CREATE INDEX idx_ingested_files_batch ON ingested_files(batch_id, pass);
