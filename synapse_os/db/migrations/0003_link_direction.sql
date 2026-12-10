-- 0003: direction of relations written with an inverse spelling (e.g. "caused_by:: [[Dengue virus]]" in the
-- Dengue note is stored as rel = 'causes' with reversed = 1, meaning Dengue virus causes Dengue).
-- links is a derived table; the DERIVED_VERSION bump makes the indexer refill it on the next start.
ALTER TABLE links ADD COLUMN reversed INTEGER NOT NULL DEFAULT 0;
