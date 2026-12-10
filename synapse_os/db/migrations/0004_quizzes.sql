-- 0004: quizzes. Questions (with their answer key) are kept here so a quiz can be graded on this computer;
-- the answers are only shown once the quiz has been answered. Each graded answer is also recorded in
-- learning_events, which is the only evidence mastery indicators are computed from.
CREATE TABLE quizzes (
  id        TEXT PRIMARY KEY,
  created   TEXT NOT NULL,
  title     TEXT NOT NULL,
  scope     TEXT NOT NULL DEFAULT '{}',
  questions TEXT NOT NULL DEFAULT '[]',
  status    TEXT NOT NULL DEFAULT 'open',
  score     REAL,
  max_score REAL,
  graded    TEXT,
  provider  TEXT
);
CREATE INDEX idx_quizzes_created ON quizzes(created);
CREATE INDEX idx_learning_ts ON learning_events(ts);
