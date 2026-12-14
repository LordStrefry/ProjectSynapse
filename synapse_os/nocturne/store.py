"""The persistent research task queue.

Tasks live in SQLite (``research_tasks``), so they survive restarts and shutdowns. A task is run by whichever
SYNAPSE process holds its *lease*; a lease that is not renewed expires, so a task whose process stopped is picked
up again and resumes from its last checkpoint. Every change of state is recorded in ``research_task_events`` and
published on the event bus, so what the interface shows is what actually happened.

States:

* waiting to run: ``queued``, ``awaiting-approval``, ``paused``, ``monitoring`` (a recurring task between runs),
  ``waiting`` (for its sub-tasks)
* running: ``planning``, ``retrieving``, ``processing``, ``analyzing``, ``verifying``
* finished: ``completed``, ``flagged`` (finished, with findings that need your review), ``failed``, ``cancelled``
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from ..util import STOPWORDS, dumps, iso, light_stem, loads, new_id, parse_iso, tokenize, truncate, utcnow

log = logging.getLogger(__name__)

STATES = {
    "queued": "Queued",
    "awaiting-approval": "Awaiting approval",
    "paused": "Paused",
    "monitoring": "Monitoring",
    "waiting": "Waiting for sub-tasks",
    "planning": "Planning",
    "retrieving": "Retrieving sources",
    "processing": "Processing",
    "analyzing": "Analyzing",
    "verifying": "Verifying",
    "completed": "Completed",
    "flagged": "Flagged for review",
    "failed": "Failed",
    "cancelled": "Cancelled",
}
ACTIVE = frozenset({"planning", "retrieving", "processing", "analyzing", "verifying"})
TERMINAL = frozenset({"completed", "flagged", "failed", "cancelled"})
SUCCESS = frozenset({"completed", "flagged"})
QUEUES = ("interactive", "background", "deep", "ingest")
KINDS = {
    "question": "Answer a question",
    "investigate": "Investigate a topic",
    "learn": "Learn a subject",
    "monitor": "Monitor new publications",
    "gaps": "Find unanswered questions",
    "contradictions": "Look for contradicting evidence",
    "verify": "Check claims against their sources",
    "analyze": "Analyse added documents in depth",
    "import": "Import a large document",
    "import-folder": "Import a folder of books",
}
# Kinds only the library creates: they carry no research request, and the task API refuses them.
INTERNAL_KINDS = frozenset({"import", "import-folder"})
DEFAULT_QUEUE = {"question": "interactive", "investigate": "deep", "learn": "background", "monitor": "background",
                 "gaps": "background", "contradictions": "deep", "verify": "background", "analyze": "background",
                 "import": "ingest", "import-folder": "ingest"}
ORIGINS = ("user", "phone", "gap", "curriculum", "monitor", "system", "subtask")
RECURRENCE = re.compile(r"^(daily|weekly|monthly|every (\d{1,3}) (hours?|days?|weeks?))$")
LEASE_SECONDS = 300
_TASK_WORDS = {"learn", "study", "investigate", "research", "explore", "monitor", "track", "follow", "look", "into",
               "find", "identify", "check", "verify", "review", "about", "please", "the", "a", "an", "level"}


class TaskError(ValueError):
    """A request about a task that cannot be carried out as asked (explained in the message)."""


def dedupe_key(kind: str, request: str) -> str:
    """Requests about the same subject get the same key, whatever the word order or plurals."""
    words = sorted({light_stem(t) for t in tokenize(request) if t not in STOPWORDS and t not in _TASK_WORDS})
    return f"{kind}:{' '.join(words)[:300]}"


def next_run(recurrence: str, after: Any = None) -> str:
    base = parse_iso(after) if isinstance(after, str) else (after or utcnow())
    m = RECURRENCE.match(recurrence or "")
    if not m:
        raise TaskError(f"Unknown repeat interval {recurrence!r} (use daily, weekly, monthly or 'every N days').")
    if m.group(1) == "daily":
        delta = timedelta(days=1)
    elif m.group(1) == "weekly":
        delta = timedelta(weeks=1)
    elif m.group(1) == "monthly":
        delta = timedelta(days=30)
    else:
        n, unit = int(m.group(2)), m.group(3)
        if n < 1:
            raise TaskError("A repeat interval must be at least 1.")
        delta = {"hour": timedelta(hours=n), "day": timedelta(days=n), "week": timedelta(weeks=n)}[unit.rstrip("s")]
        if delta < timedelta(hours=6):
            raise TaskError("Recurring research runs at most every 6 hours.")
    return iso(base + delta)


class TaskStore:
    def __init__(self, app):
        self.app = app
        self.db = app.db

    # ------------------------------------------------------------------ reading
    def get(self, task_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM research_tasks WHERE id = ?", (task_id,))
        return self._view(row) if row else None

    def require(self, task_id: str) -> dict:
        task = self.get(task_id)
        if task is None:
            raise LookupError(task_id)
        return task

    def list(self, *, states: list[str] | None = None, queue: str | None = None, root: str | None = None,
             roots_only: bool = False, limit: int = 200, origin: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM research_tasks WHERE 1=1", []
        if states:
            sql += f" AND state IN ({','.join('?' * len(states))})"
            params += states
        if queue:
            sql += " AND queue = ?"
            params.append(queue)
        if root:
            sql += " AND root_id = ?"
            params.append(root)
        if roots_only:
            sql += " AND parent_id IS NULL"
        if origin:
            sql += " AND origin = ?"
            params.append(origin)
        sql += (" ORDER BY CASE WHEN state IN ('planning','retrieving','processing','analyzing','verifying') THEN 0 "
                "WHEN state IN ('queued','waiting','awaiting-approval','monitoring','paused') THEN 1 ELSE 2 END, "
                "priority DESC, created DESC LIMIT ?")
        params.append(max(1, min(limit, 2000)))
        return [self._view(r) for r in self.db.query(sql, params)]

    def children(self, task_id: str) -> list[dict]:
        return [self._view(r) for r in self.db.query(
            "SELECT * FROM research_tasks WHERE parent_id = ? ORDER BY created", (task_id,))]

    def events(self, task_id: str, limit: int = 200) -> list[dict]:
        rows = self.db.query("SELECT * FROM research_task_events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                             (task_id, limit))
        return [{**dict(r), "data": loads(r["data"], {})} for r in rows][::-1]

    def counts(self) -> dict:
        rows = self.db.query("SELECT queue, state, COUNT(*) AS n FROM research_tasks GROUP BY queue, state")
        out: dict[str, Any] = {"by_state": {}, "by_queue": {q: {} for q in QUEUES}}
        for r in rows:
            out["by_state"][r["state"]] = out["by_state"].get(r["state"], 0) + r["n"]
            out["by_queue"].setdefault(r["queue"], {})[r["state"]] = r["n"]
        out["running"] = sum(n for s, n in out["by_state"].items() if s in ACTIVE)
        out["waiting"] = sum(out["by_state"].get(s, 0) for s in ("queued", "waiting", "monitoring"))
        out["needs_approval"] = out["by_state"].get("awaiting-approval", 0)
        return out

    @staticmethod
    def _view(row) -> dict:
        task = dict(row)
        for key in ("checkpoint", "budget", "usage", "result"):
            task[key] = loads(task.get(key), {}) or {}
        task["state_label"] = STATES.get(task["state"], task["state"])
        task["kind_label"] = KINDS.get(task["kind"], task["kind"])
        task["finished_ok"] = task["state"] in SUCCESS
        task["active"] = task["state"] in ACTIVE
        task["terminal"] = task["state"] in TERMINAL
        return task

    # ------------------------------------------------------------------ creating
    def find_duplicate(self, key: str) -> dict | None:
        row = self.db.one(f"SELECT * FROM research_tasks WHERE dedupe_key = ? AND state NOT IN "
                          f"({','.join('?' * len(TERMINAL))}) ORDER BY created LIMIT 1", (key, *TERMINAL))
        return self._view(row) if row else None

    def recently_finished(self, key: str, days: int) -> dict | None:
        if days <= 0:
            return None
        since = iso(utcnow() - timedelta(days=days))
        row = self.db.one("SELECT * FROM research_tasks WHERE dedupe_key = ? AND state IN ('completed', 'flagged') "
                          "AND finished >= ? ORDER BY finished DESC LIMIT 1", (key, since))
        return self._view(row) if row else None

    def insert(self, *, title: str, request: str, kind: str, queue: str, priority: int, origin: str,
               privacy: str, budget: dict, parent: dict | None = None, mode: str | None = None,
               agent: str | None = None, level: str | None = None, project: str | None = None,
               scheduled_for: str | None = None, recurrence: str | None = None, max_depth: int = 2,
               max_attempts: int = 3, requires_approval: bool = False, approval_reason: str | None = None,
               origin_ref: str | None = None, key: str | None = None, force: bool = False,
               depends_on: list[str] | None = None, state: str | None = None) -> dict:
        if kind not in KINDS:
            raise TaskError(f"Unknown kind of task {kind!r}.")
        if queue not in QUEUES:
            raise TaskError(f"Unknown queue {queue!r}.")
        if origin not in ORIGINS:
            raise TaskError(f"Unknown origin {origin!r}.")
        if recurrence:
            next_run(recurrence)  # validates
        task_id = new_id("tsk", 10)
        now = iso()
        state = state or ("awaiting-approval" if requires_approval else "queued")
        root_id = parent["root_id"] if parent else task_id
        depth = parent["depth"] + 1 if parent else 0
        self.db.execute(
            """INSERT INTO research_tasks(id, parent_id, root_id, title, request, kind, queue, priority, state, mode,
               agent, level, project, privacy, scheduled_for, recurrence, depth, max_depth, max_attempts, origin,
               origin_ref, dedupe_key, budget, usage, requires_approval, approval_reason, approved, created, updated,
               note_id, conversation_id, checkpoint)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (task_id, parent["id"] if parent else None, root_id, truncate(title, 200), request[:4000], kind, queue,
             max(0, min(100, int(priority))), state, mode, agent, level, project, privacy, scheduled_for, recurrence,
             depth, max_depth, max_attempts, origin, origin_ref, key or dedupe_key(kind, request), dumps(budget),
             dumps({}), int(requires_approval), approval_reason, None if requires_approval else now, now, now,
             parent["note_id"] if parent else None, parent["conversation_id"] if parent else None,
             dumps({"force": True} if force else {})),
        )
        for dep in depends_on or []:
            self.db.execute("INSERT OR IGNORE INTO research_task_deps(task_id, depends_on) VALUES(?, ?)", (task_id, dep))
        self.event(task_id, "created", state, f"{KINDS[kind]} · {queue} queue" +
                   (f" · scheduled for {scheduled_for}" if scheduled_for else ""),
                   {"origin": origin, "parent": parent["id"] if parent else None})
        return self.require(task_id)

    # ------------------------------------------------------------------ changing
    def event(self, task_id: str, kind: str, state: str | None = None, message: str | None = None,
              data: dict | None = None) -> None:
        self.db.execute("INSERT INTO research_task_events(task_id, ts, kind, state, message, data) VALUES(?,?,?,?,?,?)",
                        (task_id, iso(), kind, state, (message or "")[:1000], dumps(data or {})))
        events = getattr(self.app, "events", None)
        if events is not None:
            events.publish("task.updated", {"id": task_id, "kind": kind, "state": state,
                                            "message": (message or "")[:300]})

    def update(self, task_id: str, *, event: str | None = None, message: str | None = None, **fields) -> None:
        """Change fields of a task (JSON fields are serialised) and record an event if asked."""
        if not fields and not event and message is None:
            return
        fields["updated"] = iso()
        for key in ("checkpoint", "budget", "usage", "result"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        if message is not None:
            fields["message"] = message[:500]
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE research_tasks SET {cols} WHERE id = ?", (*fields.values(), task_id))
        if event:
            self.event(task_id, event, fields.get("state"), message)

    def set_state(self, task_id: str, state: str, message: str | None = None, *, only_from: set[str] | None = None,
                  **fields) -> bool:
        if state not in STATES:
            raise TaskError(f"Unknown state {state!r}")
        now = iso()
        fields = {"state": state, "updated": now, **fields}
        if message is not None:
            fields["message"] = message[:500]
        if state in TERMINAL:
            fields.setdefault("finished", now)
            fields.setdefault("lease_owner", None)
            fields.setdefault("lease_expires", None)
        for key in ("checkpoint", "budget", "usage", "result"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        cols = ", ".join(f"{k} = ?" for k in fields)
        sql = f"UPDATE research_tasks SET {cols} WHERE id = ?"
        params: list[Any] = [*fields.values(), task_id]
        if only_from:
            sql += f" AND state IN ({','.join('?' * len(only_from))})"
            params += list(only_from)
        cur = self.db.execute(sql, params)
        if cur.rowcount:
            self.event(task_id, "state", state, message)
        return bool(cur.rowcount)

    # ------------------------------------------------------------------ leasing
    def lease(self, queue: str, owner: str, *, now: str | None = None, seconds: int = LEASE_SECONDS) -> dict | None:
        """Claim the next task of ``queue`` that may run now. Returns it, or None."""
        now = now or iso()
        expires = iso(parse_iso(now) + timedelta(seconds=seconds))
        rows = self.db.query(
            f"""SELECT * FROM research_tasks WHERE queue = ?
                AND (lease_owner IS NULL OR lease_expires IS NULL OR lease_expires < ?)
                AND ((state = 'queued' AND (scheduled_for IS NULL OR scheduled_for <= ?)
                      AND (next_attempt IS NULL OR next_attempt <= ?) AND approved IS NOT NULL)
                     OR (state = 'monitoring' AND scheduled_for IS NOT NULL AND scheduled_for <= ?)
                     OR (state = 'waiting' AND (next_attempt IS NULL OR next_attempt <= ?))
                     OR state IN ({','.join('?' * len(ACTIVE))}))
                ORDER BY priority DESC, created ASC LIMIT 50""",
            (queue, now, now, now, now, now, *ACTIVE))
        for row in rows:
            if row["state"] == "waiting" and self.open_children(row["id"]):
                continue
            blocked = self.unmet_dependencies(row["id"])
            if blocked is None:
                continue
            if blocked:
                self.set_state(row["id"], "failed", "A task it depends on did not finish: " + ", ".join(blocked),
                               only_from={"queued"})
                continue
            cur = self.db.execute(
                "UPDATE research_tasks SET lease_owner = ?, lease_expires = ?, updated = ? WHERE id = ? AND "
                "(lease_owner IS NULL OR lease_expires IS NULL OR lease_expires < ?)",
                (owner, expires, now, row["id"], now))
            if cur.rowcount:
                return self.require(row["id"])
        return None

    def renew(self, task_id: str, owner: str, seconds: int = LEASE_SECONDS) -> bool:
        cur = self.db.execute("UPDATE research_tasks SET lease_expires = ? WHERE id = ? AND lease_owner = ?",
                              (iso(utcnow() + timedelta(seconds=seconds)), task_id, owner))
        return bool(cur.rowcount)

    def release(self, task_id: str, owner: str) -> None:
        self.db.execute("UPDATE research_tasks SET lease_owner = NULL, lease_expires = NULL WHERE id = ? AND "
                        "lease_owner = ?", (task_id, owner))

    def open_children(self, task_id: str) -> int:
        return self.db.scalar(f"SELECT COUNT(*) FROM research_tasks WHERE parent_id = ? AND state NOT IN "
                              f"({','.join('?' * len(TERMINAL))})", (task_id, *TERMINAL)) or 0

    def unmet_dependencies(self, task_id: str) -> list[str] | None:
        """None: dependencies still running. []: all done. Otherwise the titles of dependencies that failed."""
        rows = self.db.query("SELECT t.title, t.state FROM research_task_deps d JOIN research_tasks t ON "
                             "t.id = d.depends_on WHERE d.task_id = ?", (task_id,))
        failed = [r["title"] for r in rows if r["state"] in ("failed", "cancelled")]
        if failed:
            return failed
        if any(r["state"] not in SUCCESS for r in rows):
            return None
        return []

    def recover(self, alive) -> list[str]:
        """Tasks whose process stopped while running go back to the queue (to resume from their checkpoint).

        ``alive(owner)`` says whether a lease owner's process is still running. A task interrupted three times
        fails instead, so a task that crashes SYNAPSE cannot keep doing so.
        """
        rows = self.db.query("SELECT id, lease_owner, state, interruptions FROM research_tasks WHERE "
                             "lease_owner IS NOT NULL")
        recovered = []
        for r in rows:
            if alive(r["lease_owner"]):
                continue
            if r["state"] in ACTIVE:
                if r["interruptions"] + 1 >= 3:
                    self.set_state(r["id"], "failed", "SYNAPSE stopped three times while running this task",
                                   interruptions=r["interruptions"] + 1)
                else:
                    self.set_state(r["id"], "queued", "Resuming after SYNAPSE was stopped",
                                   interruptions=r["interruptions"] + 1, lease_owner=None, lease_expires=None)
            else:
                self.release(r["id"], r["lease_owner"])
            recovered.append(r["id"])
        return recovered

    # ------------------------------------------------------------------ actions you can take
    def pause(self, task_id: str) -> dict:
        task = self.require(task_id)
        if task["terminal"]:
            raise TaskError(f"This task is already {task['state_label'].lower()}.")
        if task["state"] == "paused":
            return task
        resume_to = "queued" if task["state"] in ACTIVE else task["state"]
        self.set_state(task_id, "paused", "Paused by you", paused_state=resume_to)
        for child in self.children(task_id):
            if not child["terminal"] and child["state"] != "paused":
                self.pause(child["id"])
        return self.require(task_id)

    def resume(self, task_id: str) -> dict:
        task = self.require(task_id)
        if task["state"] != "paused":
            raise TaskError("Only a paused task can be resumed.")
        self.set_state(task_id, task["paused_state"] or "queued", "Resumed", paused_state=None)
        for child in self.children(task_id):
            if child["state"] == "paused":
                self.resume(child["id"])
        return self.require(task_id)

    def cancel(self, task_id: str) -> dict:
        task = self.require(task_id)
        if task["terminal"]:
            raise TaskError(f"This task is already {task['state_label'].lower()}.")
        self.set_state(task_id, "cancelled", "Cancelled by you")
        for child in self.children(task_id):
            if not child["terminal"]:
                self.cancel(child["id"])
        return self.require(task_id)

    def approve(self, task_id: str) -> dict:
        task = self.require(task_id)
        if task["state"] != "awaiting-approval":
            raise TaskError("This task is not waiting for approval.")
        self.set_state(task_id, "queued", "Approved by you", approved=iso())
        return self.require(task_id)

    def retry(self, task_id: str) -> dict:
        task = self.require(task_id)
        if task["state"] not in ("failed", "cancelled"):
            raise TaskError("Only a failed or cancelled task can be tried again.")
        self.set_state(task_id, "queued", "Queued again by you", attempts=0, next_attempt=None, interruptions=0,
                       finished=None, approved=task["approved"] or iso())
        return self.require(task_id)

    def run_now(self, task_id: str) -> dict:
        """Start a task as soon as a worker is free, regardless of the schedule and the computer's load."""
        task = self.require(task_id)
        if task["state"] == "paused":
            task = self.resume(task_id)
        if task["state"] == "waiting":
            started = [self.run_now(c["id"])["id"] for c in self.children(task_id)
                       if c["state"] in ("queued", "monitoring", "paused")]
            if not started:
                raise TaskError("This task is waiting for sub-tasks that are already running or need approval.")
            self.event(task_id, "run-now", None, f"Started {len(started)} sub-task(s) now (you chose Run now)")
            return self.require(task_id)
        if task["state"] not in ("queued", "monitoring"):
            raise TaskError("Only a queued, paused, waiting or monitoring task can be started now.")
        checkpoint = {**task["checkpoint"], "force": True}
        self.update(task_id, scheduled_for=iso(), next_attempt=None, checkpoint=checkpoint, event="run-now",
                    message="Starting as soon as a worker is free (you chose Run now)")
        return self.require(task_id)

    def delete_finished(self, older_than_days: int = 180) -> int:
        """Housekeeping: forget the queue records of finished tasks (their findings stay in the vault)."""
        since = iso(utcnow() - timedelta(days=older_than_days))
        cur = self.db.execute(f"DELETE FROM research_tasks WHERE parent_id IS NULL AND state IN "
                              f"({','.join('?' * len(TERMINAL))}) AND finished < ? AND recurrence IS NULL",
                              (*TERMINAL, since))
        return cur.rowcount
