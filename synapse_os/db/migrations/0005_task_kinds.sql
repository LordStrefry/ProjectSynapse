-- 0005: project workspaces. A checkbox in a project's "Milestones" or "Objectives" section is a milestone or an
-- objective, not a to-do; "completed" is the Obsidian Tasks done date (✅ YYYY-MM-DD) when one is written.
-- tasks is a derived table; the DERIVED_VERSION bump makes the indexer refill it on the next start.
ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'task';
ALTER TABLE tasks ADD COLUMN completed TEXT;
CREATE INDEX idx_tasks_due ON tasks(done, due);
