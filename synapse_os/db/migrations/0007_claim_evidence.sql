-- 0007: claim-level verification and the review center.
-- claim_evidence is DERIVED: each row is an evidence line written under a claim in the vault
-- ("    - supports:: [[Source]] · abstract: Results · “quote” [checked:: …] [method:: …]"), so `synapse rebuild`
-- recreates it. The DERIVED_VERSION bump makes the indexer refill claims (new certainty column) on the next start.
CREATE TABLE claim_evidence (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  claim_id  TEXT NOT NULL,
  note_id   TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  verdict   TEXT NOT NULL,
  dst_name  TEXT,
  dst_id    TEXT,
  location  TEXT,
  quote     TEXT,
  basis     TEXT,
  method    TEXT,
  score     REAL,
  checked   TEXT,
  by        TEXT,
  review    INTEGER NOT NULL DEFAULT 0,
  note      TEXT,
  line      INTEGER
);
CREATE INDEX idx_claim_evidence_claim ON claim_evidence(claim_id);
CREATE INDEX idx_claim_evidence_note ON claim_evidence(note_id);
CREATE INDEX idx_claim_evidence_dst ON claim_evidence(dst_id);
ALTER TABLE claims ADD COLUMN certainty TEXT;

-- Review center: how important an item is, which group it belongs to, and who raised it.
ALTER TABLE review_items ADD COLUMN severity TEXT NOT NULL DEFAULT 'normal';
ALTER TABLE review_items ADD COLUMN category TEXT;
ALTER TABLE review_items ADD COLUMN origin TEXT;
ALTER TABLE review_items ADD COLUMN snoozed_until TEXT;
CREATE INDEX idx_review_category ON review_items(category, status);
