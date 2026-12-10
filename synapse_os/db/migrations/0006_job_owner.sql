-- 0006: which process runs a job. Several SYNAPSE processes share one database (the web server, the command line,
-- the MCP server Claude starts); a process marks a job "interrupted" only when the process that owned it is gone.
ALTER TABLE jobs ADD COLUMN owner TEXT;
