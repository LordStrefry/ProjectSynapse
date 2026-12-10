-- 0002: content hashes for claims and memories so their search vectors can be cached and reused.
-- Derived tables are refilled by the indexer (DERIVED_VERSION bump triggers a rebuild on startup).
ALTER TABLE claims ADD COLUMN hash TEXT;
ALTER TABLE memories ADD COLUMN hash TEXT;
CREATE INDEX IF NOT EXISTS idx_claims_hash ON claims(hash);
CREATE INDEX IF NOT EXISTS idx_memories_hash ON memories(hash);
