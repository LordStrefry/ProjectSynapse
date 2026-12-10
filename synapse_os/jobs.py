"""Background jobs (document ingestion, backups, rebuilds) with persisted progress.

Jobs run in a small thread pool. Their state lives in the ``jobs`` table so the interface can show
progress, and a job interrupted by a shutdown is marked as such on the next start instead of being
reported as still running. Several processes share the database (web server, command line, MCP server), so a
job is only declared interrupted when the process that owned it no longer holds its lock file.
"""

from __future__ import annotations

import logging
import os
import threading
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_for_futures
from typing import Any, Callable

from .proclock import ProcessLock, is_alive
from .util import dumps, iso, loads, new_id

log = logging.getLogger(__name__)

Progress = Callable[[float, str], None]


class JobManager:
    def __init__(self, app, workers: int = 2):
        self.app = app
        self.db = app.db
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="synapse-job")
        self._lock = threading.Lock()
        self._running: set[Future] = set()
        self._run_dir = app.paths.run_dir
        self.owner = f"{os.getpid()}-{new_id('p', 6)[2:]}"
        self._lock_file = ProcessLock(self._run_dir / f"jobs-{self.owner}.lock")
        if not self._lock_file.acquire():  # pragma: no cover - a fresh random name cannot be locked already
            raise RuntimeError("could not take the job lock file")
        self._recover()

    def _recover(self) -> None:
        """Mark jobs whose process has gone as interrupted; leave other live processes' jobs alone."""
        rows = self.db.query("SELECT id, owner FROM jobs WHERE status IN ('queued', 'running')")
        dead = [r["id"] for r in rows
                if r["owner"] != self.owner and not (r["owner"] and is_alive(self._run_dir / f"jobs-{r['owner']}.lock"))]
        for job_id in dead:
            self.db.execute("UPDATE jobs SET status = 'interrupted', finished = ?, error = 'SYNAPSE was stopped while "
                            "this job was running' WHERE id = ? AND status IN ('queued', 'running')", (iso(), job_id))
        # Lock files of processes that have exited are left behind only after a crash; tidy them up.
        if self._run_dir.exists():
            for path in self._run_dir.glob("jobs-*.lock"):
                if path != self._lock_file.path and not is_alive(path):
                    try:
                        path.unlink()
                    except OSError:
                        pass

    def submit(self, kind: str, func: Callable[[Progress], Any], *, params: dict | None = None,
               message: str = "Queued") -> str:
        job_id = new_id("job", 10)
        self.db.execute("INSERT INTO jobs(id, kind, status, progress, message, created, params, owner) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (job_id, kind, "queued", 0.0, message, iso(), dumps(params or {}), self.owner))
        self._publish(job_id)
        future = self._pool.submit(self._run, job_id, func)
        with self._lock:
            self._running.add(future)
        future.add_done_callback(self._finished)
        return job_id

    def _finished(self, future: Future) -> None:
        with self._lock:
            self._running.discard(future)

    def run_inline(self, kind: str, func: Callable[[Progress], Any], *, params: dict | None = None) -> dict:
        """Run a job synchronously (CLI and tests) while still recording it."""
        job_id = new_id("job", 10)
        self.db.execute("INSERT INTO jobs(id, kind, status, progress, message, created, params, owner) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (job_id, kind, "queued", 0.0, "Starting", iso(), dumps(params or {}), self.owner))
        self._run(job_id, func)
        return self.get(job_id)

    def _progress(self, job_id: str) -> Progress:
        def update(fraction: float, message: str = "") -> None:
            self.db.execute("UPDATE jobs SET progress = ?, message = ? WHERE id = ?",
                            (max(0.0, min(1.0, float(fraction))), message[:300], job_id))
            self._publish(job_id)

        return update

    def _run(self, job_id: str, func: Callable[[Progress], Any]) -> None:
        self.db.execute("UPDATE jobs SET status = 'running', started = ?, message = 'Running' WHERE id = ?",
                        (iso(), job_id))
        self._publish(job_id)
        try:
            result = func(self._progress(job_id))
            self.db.execute("UPDATE jobs SET status = 'done', progress = 1.0, finished = ?, result = ?, message = ? "
                            "WHERE id = ?", (iso(), dumps(result if result is not None else {}), "Done", job_id))
        except Exception as exc:  # noqa: BLE001 - recorded and shown to the user
            log.warning("job %s failed: %s\n%s", job_id, exc, traceback.format_exc())
            self.db.execute("UPDATE jobs SET status = 'failed', finished = ?, error = ?, message = ? WHERE id = ?",
                            (iso(), f"{type(exc).__name__}: {exc}"[:1000], "Failed", job_id))
        self._publish(job_id)

    def _publish(self, job_id: str) -> None:
        job = self.get(job_id)
        if job and self.app.events:
            self.app.events.publish("job.updated", job)

    def get(self, job_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if row is None:
            return None
        out = dict(row)
        out["result"] = loads(out.get("result"), {})
        out["params"] = loads(out.get("params"), {})
        return out

    def list(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        sql = "SELECT id FROM jobs" + (" WHERE kind = ?" if kind else "") + " ORDER BY created DESC LIMIT ?"
        rows = self.db.query(sql, ((kind, limit) if kind else (limit,)))
        return [self.get(r["id"]) for r in rows]

    def shutdown(self, timeout: float = 10.0) -> None:
        """Stop accepting jobs, cancel queued ones and give running ones ``timeout`` seconds to finish.

        A job still running after that is left to the process exit; it is marked "interrupted" on the next start.
        """
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            running = [f for f in self._running if not f.done()]
        if running and timeout > 0:
            wait_for_futures(running, timeout=timeout)
        if all(f.done() for f in running):
            # Nothing of ours is still running: give up the lock now. Otherwise the operating system releases it
            # when the process exits, and the next SYNAPSE process marks the leftover jobs as interrupted.
            self._lock_file.release()
