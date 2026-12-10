"""NOCTURNE: the research queue that works while you do not.

``Nocturne`` is what the API, the command line and the scheduler use: submit a request, see tasks and their
history, pause, resume, cancel, approve, retry, and run what is due. The scheduler (``start``) runs one worker per
queue (interactive, background learning, deep research) in the process that holds the research-queue lock, so
only one SYNAPSE process on a computer runs research at a time.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from ..proclock import ProcessLock, is_alive
from ..sentinel import injection_score, scan_sensitive
from ..util import iso, new_id, parse_iso, truncate, utcnow
from . import planner
from .gaps import GapService
from .gates import Sensors, evaluate, next_window_start
from .store import (ACTIVE, DEFAULT_QUEUE, KINDS, QUEUES, SUCCESS, TaskError, TaskStore, dedupe_key,
                    next_run)

log = logging.getLogger(__name__)

PRIORITY = {"interactive": 80, "deep": 50, "background": 40}
AUTO_ORIGINS = ("gap", "curriculum", "system")


class Nocturne:
    def __init__(self, app):
        self.app = app
        self.store = TaskStore(app)
        self.gaps = GapService(app)
        self.sensors = Sensors()
        self.owner = f"{os.getpid()}-{new_id('p', 6)[2:]}"
        self._owner_lock: ProcessLock | None = None
        self._scheduler_lock: ProcessLock | None = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._interactive = 0
        self._interactive_lock = threading.Lock()
        self._running: dict[str, str] = {}  # queue -> task id

    # ------------------------------------------------------------------ settings
    @property
    def cfg(self):
        return self.app.config.nocturne

    def budget(self) -> dict:
        cfg = self.cfg
        return {"max_minutes": cfg.max_minutes_per_task, "max_requests": cfg.max_requests_per_task,
                "max_model_calls": cfg.max_model_calls_per_task, "max_subtasks": cfg.max_subtasks,
                "local_only": cfg.local_models_only}

    # ------------------------------------------------------------------ submitting
    def resolve_when(self, when: str | None) -> str | None:
        """"now"/None → as soon as possible; "tonight" → the next research window; an ISO time → that time."""
        if not when or when == "now":
            return None
        if when == "tonight":
            cfg = self.cfg
            start, end = (cfg.window_start, cfg.window_end) if cfg.schedule in ("overnight", "custom") \
                else ("22:00", "07:00")
            local = next_window_start(datetime.now().astimezone(), start, end)
            return iso(local.astimezone().astimezone(utcnow().tzinfo))
        moment = parse_iso(when)
        if moment is None:
            raise TaskError("Give the time as 'now', 'tonight' or an ISO date and time.")
        if moment > utcnow() + timedelta(days=366):
            raise TaskError("A task can be scheduled at most a year ahead.")
        return iso(max(moment, utcnow()))

    def submit(self, request: str, *, kind: str | None = None, queue: str | None = None, when: str | None = None,
               priority: int | None = None, mode: str | None = None, agent: str | None = None,
               level: str | None = None, project: str | None = None, privacy: str | None = None,
               recurrence: str | None = None, origin: str = "user", origin_ref: str | None = None) -> dict:
        """Add a research request to the queue. Returns {"task", "duplicate", "note"}."""
        from ..agents.registry import AGENTS
        from ..research.engine import MODES
        from ..schema import PRIVACY_CLASSES

        request = " ".join((request or "").split())
        if not 3 <= len(request) <= 4000:
            raise TaskError("A research request needs between 3 and 4000 characters.")
        findings = scan_sensitive(request)
        if any(f.severity == "block" for f in findings):
            kinds = ", ".join(sorted({f.kind for f in findings if f.severity == "block"}))
            raise TaskError(f"This request looks like it contains personal identifiers ({kinds}). Research requests "
                            "are sent to public research services, so remove them first.")
        kind = kind or planner.classify(request)
        if kind not in KINDS:
            raise TaskError(f"Unknown kind of task {kind!r}.")
        if mode and mode not in MODES:
            raise TaskError(f"Unknown research mode {mode!r}.")
        if agent and agent not in AGENTS:
            raise TaskError(f"Unknown agent {agent!r}.")
        privacy = privacy or "personal"
        if privacy not in PRIVACY_CLASSES:
            raise TaskError(f"Unknown privacy class {privacy!r}.")
        if level and level not in planner.LEVELS:
            raise TaskError(f"Unknown level {level!r} (use {', '.join(planner.LEVELS)}).")
        scheduled = self.resolve_when(when)
        queue = queue or ("deep" if kind == "question" and scheduled else DEFAULT_QUEUE[kind])
        if queue not in QUEUES:
            raise TaskError(f"Unknown queue {queue!r}.")
        if kind == "monitor" and not recurrence:
            recurrence = "weekly"
        if recurrence:
            next_run(recurrence)
        key = dedupe_key(kind, request)
        duplicate = self.store.find_duplicate(key)
        if duplicate is not None:
            return {"task": duplicate, "duplicate": True,
                    "note": "The same request is already in the queue, so it was not added twice."}
        note = None
        previous = self.store.recently_finished(key, self.cfg.cooldown_days)
        if previous is not None:
            if origin in AUTO_ORIGINS:
                return {"task": previous, "duplicate": True,
                        "note": f"Researched on {previous['finished'][:10]}; not repeated within "
                                f"{self.cfg.cooldown_days} days."}
            note = f"You researched this on {previous['finished'][:10]}; it will run again."
        needs_approval = origin in AUTO_ORIGINS and self.cfg.autonomy != "within-approved"
        task = self.store.insert(
            title=planner.title_for(kind, request), request=request, kind=kind, queue=queue,
            priority=priority if priority is not None else PRIORITY[queue], origin=origin, privacy=privacy,
            budget=self.budget(), mode=mode, agent=agent, level=level or planner.detect_level(request),
            project=project, scheduled_for=scheduled, recurrence=recurrence, max_depth=self.cfg.max_depth,
            max_attempts=self.cfg.max_attempts, requires_approval=needs_approval,
            approval_reason="SYNAPSE proposed this research" if needs_approval else None, origin_ref=origin_ref,
            key=key)
        if needs_approval:
            self._ask_approval(task)
        self._wake.set()
        return {"task": task, "duplicate": False, "note": note}

    def subtask(self, parent: dict, request: str, *, kind: str, origin: str, queue: str | None = None,
                mode: str | None = None, level: str | None = None,
                origin_ref: str | None = None) -> tuple[dict | None, str]:
        """A task created while working on ``parent``, within its depth and sub-task limits."""
        cfg = self.cfg
        if parent["depth"] + 1 > min(parent["max_depth"], cfg.max_depth):
            return None, f"deeper than the limit of {min(parent['max_depth'], cfg.max_depth)} level(s)"
        siblings = self.app.db.scalar("SELECT COUNT(*) FROM research_tasks WHERE parent_id = ?", (parent["id"],))
        limit = int((parent["budget"] or {}).get("max_subtasks", cfg.max_subtasks))
        if siblings >= min(limit, cfg.max_subtasks):
            return None, f"this task already has {siblings} sub-task(s), the limit"
        if origin in AUTO_ORIGINS:
            today = iso(utcnow().replace(hour=0, minute=0, second=0))
            made = self.app.db.scalar(
                f"SELECT COUNT(*) FROM research_tasks WHERE origin IN ({','.join('?' * len(AUTO_ORIGINS))}) AND "
                "created >= ?", (*AUTO_ORIGINS, today))
            if made >= cfg.max_auto_tasks_per_day:
                return None, f"SYNAPSE already proposed {made} task(s) today, the daily limit"
        request = " ".join(request.split())
        key = dedupe_key(kind, request)
        if self.store.find_duplicate(key) is not None:
            return None, "the same research is already queued"
        if self.store.recently_finished(key, cfg.cooldown_days) is not None:
            return None, f"researched within the last {cfg.cooldown_days} days"
        needs_approval = origin in AUTO_ORIGINS and cfg.autonomy != "within-approved"
        budget = dict(parent["budget"] or self.budget())
        task = self.store.insert(
            title=planner.title_for(kind, request), request=request, kind=kind, queue=queue or parent["queue"],
            priority=max(0, parent["priority"] - 5), origin=origin, privacy=parent["privacy"], budget=budget,
            parent=parent, mode=mode, agent=parent["agent"], level=level or parent["level"],
            project=parent["project"], max_depth=parent["max_depth"], max_attempts=parent["max_attempts"],
            requires_approval=needs_approval,
            approval_reason=f"Found while researching “{truncate(parent['title'], 80)}”" if needs_approval else None,
            origin_ref=origin_ref, key=key)
        if needs_approval:
            self._ask_approval(task)
        self._wake.set()
        return task, "queued"

    def research_gap(self, gap_id: str, *, origin: str = "user") -> dict:
        """Queue research on a knowledge gap. You asked for it, so it needs no further approval."""
        gap = self.gaps.get(gap_id)
        if gap is None:
            raise LookupError(gap_id)
        request = gap["topic"] if gap["kind"] in ("open-question", "literature-gap") else f"What is {gap['topic']}?"
        kind = "gaps" if gap["kind"] == "open-question" else "question"
        out = self.submit(request, kind=kind, origin=origin, origin_ref=gap_id,
                          queue="background" if kind == "question" else None)
        self.gaps.set_status(gap_id, "queued", task_id=out["task"]["id"])
        self.app.review.resolve_by_key_prefix(f"foundation:{gap_id}", "research queued")
        return out

    def _ask_approval(self, task: dict) -> None:
        self.app.review.add("approval-required", f"Research: {truncate(task['title'], 140)}",
                            task["approval_reason"] or "SYNAPSE would like to research this.",
                            dedupe_key=f"approve-task:{task['id']}",
                            data={"task_id": task["id"], "request": task["request"], "kind": task["kind"]},
                            severity="normal", category="approval", origin="research-queue")

    # ------------------------------------------------------------------ actions
    def action(self, task_id: str, action: str) -> dict:
        store = self.store
        if action == "pause":
            task = store.pause(task_id)
        elif action == "resume":
            task = store.resume(task_id)
        elif action == "cancel":
            task = store.cancel(task_id)
            self.app.review.resolve_by_key_prefix(f"approve-task:{task_id}", "task cancelled")
        elif action == "approve":
            task = store.approve(task_id)
            self.app.review.resolve_by_key_prefix(f"approve-task:{task_id}", "approved")
        elif action == "retry":
            task = store.retry(task_id)
        elif action == "run-now":
            task = store.run_now(task_id)
        else:
            raise TaskError(f"Unknown action {action!r}.")
        self._wake.set()
        return task

    def detail(self, task_id: str) -> dict:
        task = self.store.require(task_id)
        task["events"] = self.store.events(task_id)
        task["children"] = self.store.children(task_id)
        task["dependencies"] = [dict(r) for r in self.app.db.query(
            "SELECT t.id, t.title, t.state FROM research_task_deps d JOIN research_tasks t ON t.id = d.depends_on "
            "WHERE d.task_id = ?", (task_id,))]
        if task["note_id"]:
            try:
                row = self.app.notes.get_row(task["note_id"])
                task["note"] = {"id": row["id"], "title": row["title"], "path": row["path"]}
            except LookupError:
                task["note"] = None
        return task

    # ------------------------------------------------------------------ gates and limits
    def daily_usage(self) -> dict:
        start = iso(utcnow().replace(hour=0, minute=0, second=0))
        db = self.app.db
        requests = db.scalar("SELECT COUNT(*) FROM transmissions WHERE channel = 'research' AND ts >= ? AND allowed = 1",
                             (start,)) or 0
        # finished means it did its work (completed or flagged), not that it was cancelled or failed
        finished = db.scalar(f"SELECT COUNT(*) FROM research_tasks WHERE finished >= ? AND state IN "
                             f"({','.join('?' * len(SUCCESS))})", (start, *SUCCESS)) or 0
        notes = 0
        for row in db.query("SELECT usage FROM research_tasks WHERE last_run >= ?", (start,)):
            from ..util import loads

            notes += int((loads(row["usage"], {}) or {}).get("notes_created", 0))
        auto = db.scalar(f"SELECT COUNT(*) FROM research_tasks WHERE origin IN ({','.join('?' * len(AUTO_ORIGINS))}) "
                         "AND created >= ?", (*AUTO_ORIGINS, start)) or 0
        return {"since": start, "requests": requests, "tasks_finished": finished, "notes_created": notes,
                "tasks_proposed": auto}

    def gate(self, queue: str, *, force: bool = False) -> dict:
        verdict = evaluate(self.cfg, queue, self.sensors.read(), force=force)
        if queue != "interactive" and not force:
            usage = self.daily_usage()
            if usage["requests"] >= self.cfg.max_requests_per_day:
                verdict["reasons"].append({"check": "daily-requests", "ok": False,
                                           "detail": f"today's limit of {self.cfg.max_requests_per_day} outside "
                                                     "requests is reached; research continues tomorrow"})
            if usage["notes_created"] >= self.cfg.max_new_notes_per_day:
                verdict["reasons"].append({"check": "daily-notes", "ok": False,
                                           "detail": f"today's limit of {self.cfg.max_new_notes_per_day} new notes "
                                                     "is reached"})
            verdict["ok"] = all(r["ok"] for r in verdict["reasons"])
        return verdict

    @contextlib.contextmanager
    def interactive(self):
        """Wrap a question you are asking yourself: background research waits until it is answered."""
        with self._interactive_lock:
            self._interactive += 1
        try:
            yield
        finally:
            with self._interactive_lock:
                self._interactive -= 1

    def wait_for_interactive(self, ctx, max_wait: float = 900.0, step: float = 0.25) -> float:
        """Background and deep research give way while you are asking SYNAPSE something yourself."""
        if ctx.task["queue"] == "interactive":
            return 0.0
        waited = 0.0
        while self._interactive > 0 and waited < max_wait and not self._stop.is_set():
            if waited == 0:
                self.store.update(ctx.id, message="Giving way while you use SYNAPSE")
            time.sleep(step)
            waited += step
            if waited % 30 < step:
                self.store.renew(ctx.id, ctx.owner)
        ctx.yielded += waited
        return waited

    # ------------------------------------------------------------------ finishing
    def finish(self, ctx, partial: str | None = None) -> str:
        from .report import summary_line, write_report

        store = self.store
        task = store.require(ctx.id)
        if task["state"] in ("cancelled", "paused"):
            store.release(ctx.id, ctx.owner)
            return task["state"]
        flags = ctx.checkpoint.get("flags") or []
        important = [f for f in flags if f.get("severity") == "important" or f.get("kind") == "contradiction"]
        state = "flagged" if important else "completed"
        result = {"flags": len(flags), "important_flags": len(important), "usage": ctx.usage, "partial": partial,
                  "summary": summary_line(ctx.checkpoint, ctx.usage, partial)}
        allowed_from = ACTIVE | {"queued", "waiting", "monitoring"}
        if task["recurrence"]:
            when = next_run(task["recurrence"])
            keep = {"stages": {}, "flags": [], "monitor": ctx.checkpoint.get("monitor", {}),
                    "last_flags": flags[-20:]}
            store.set_state(ctx.id, "monitoring", f"Run finished; next run {when[:16].replace('T', ' ')} UTC",
                            only_from=allowed_from, scheduled_for=when, checkpoint=keep, result=result, progress=0,
                            lease_owner=None, lease_expires=None, attempts=0, finished=iso())
            final = "monitoring"
        else:
            message = ("Finished early: " + partial) if partial else (
                f"Finished with {len(important)} finding(s) for your review" if important else "Finished")
            store.set_state(ctx.id, state, message, only_from=allowed_from, result=result, progress=1.0)
            final = state
        if task["parent_id"] is None:
            try:
                write_report(self, ctx.id, checkpoint=ctx.checkpoint, partial=partial)
            except Exception:  # noqa: BLE001 - the report is a convenience; the task records are complete
                log.exception("could not write the research report")
        else:
            self._update_parent(task["parent_id"])
        self._wake.set()
        return final

    def fail(self, ctx, exc: BaseException, tb: str) -> str:
        store = self.store
        task = store.require(ctx.id)
        attempts = task["attempts"] + 1
        error = f"{type(exc).__name__}: {truncate(str(exc), 400)}"
        if task["state"] in ("cancelled", "paused"):
            store.release(ctx.id, ctx.owner)
            return task["state"]
        if attempts < task["max_attempts"]:
            from .runner import BACKOFF_MINUTES

            delay = BACKOFF_MINUTES[min(attempts - 1, len(BACKOFF_MINUTES) - 1)]
            when = iso(utcnow() + timedelta(minutes=delay))
            store.set_state(ctx.id, "queued", f"Attempt {attempts} failed ({error}); trying again in {delay} min",
                            only_from=ACTIVE | {"queued", "waiting", "monitoring"}, attempts=attempts,
                            next_attempt=when, last_error=error, lease_owner=None, lease_expires=None)
            store.event(ctx.id, "error", None, error, {"traceback": tb[-2000:]})
            return "queued"
        store.set_state(ctx.id, "failed", f"Failed after {attempts} attempt(s): {error}",
                        only_from=ACTIVE | {"queued", "waiting", "monitoring"}, attempts=attempts, last_error=error)
        store.event(ctx.id, "error", None, error, {"traceback": tb[-2000:]})
        self.app.review.add("research-failure", f"Research failed: {truncate(task['title'], 120)}", error,
                            dedupe_key=f"task-failed:{ctx.id}", data={"task_id": ctx.id},
                            category="system", origin="research-queue")
        if task["parent_id"]:
            self._update_parent(task["parent_id"])
        return "failed"

    def _update_parent(self, parent_id: str) -> None:
        parent = self.store.get(parent_id)
        children = self.store.children(parent_id)
        if not children or parent is None or parent["terminal"]:
            return
        done = sum(1 for c in children if c["terminal"])
        self.store.update(parent_id, progress=round(done / len(children), 3),
                          message=f"{done} of {len(children)} sub-task(s) finished")

    # ------------------------------------------------------------------ running
    def _ensure_owner_lock(self) -> None:
        if self._owner_lock is None:
            lock = ProcessLock(self.app.paths.run_dir / f"nocturne-{self.owner}.lock")
            if lock.acquire():
                self._owner_lock = lock

    def owner_alive(self, owner: str) -> bool:
        return owner == self.owner or is_alive(self.app.paths.run_dir / f"nocturne-{owner}.lock")

    def recover(self) -> list[str]:
        self._ensure_owner_lock()
        return self.store.recover(self.owner_alive)

    def run_next(self, queue: str, *, respect_gates: bool = True) -> dict | None:
        """Lease and run the next due task of ``queue``. Returns {"task", "state"} or None if nothing ran."""
        from .runner import execute

        self._ensure_owner_lock()
        task = self.store.lease(queue, self.owner)
        if task is None:
            return None
        if respect_gates and not task["checkpoint"].get("force"):
            verdict = self.gate(queue)
            if not verdict["ok"]:
                why = "; ".join(r["detail"] for r in verdict["reasons"] if not r["ok"])
                self.store.release(task["id"], self.owner)
                if task["message"] != f"Waiting: {why}":
                    self.store.update(task["id"], message=f"Waiting: {why}")
                return None
        self._running[queue] = task["id"]
        try:
            state = execute(self, task, self.owner)
        finally:
            self._running.pop(queue, None)
        return {"task": task["id"], "state": state}

    def run_pending(self, *, queues: tuple[str, ...] = QUEUES, max_tasks: int = 100,
                    respect_gates: bool = True) -> list[dict]:
        """Run due tasks in this thread until none is left (the command line, and tests)."""
        self.recover()
        ran: list[dict] = []
        idle_rounds = 0
        while len(ran) < max_tasks and idle_rounds < 2:
            progressed = False
            for queue in queues:
                outcome = self.run_next(queue, respect_gates=respect_gates)
                if outcome is not None:
                    ran.append(outcome)
                    progressed = True
                    if len(ran) >= max_tasks:
                        break
            idle_rounds = 0 if progressed else idle_rounds + 1
        return ran

    def start(self, stop: threading.Event | None = None, poll: float = 5.0) -> bool:
        """Start the scheduler threads, unless another SYNAPSE process on this computer runs them already."""
        if self._threads:
            return True
        lock = ProcessLock(self.app.paths.run_dir / "nocturne-scheduler.lock")
        if not lock.acquire():
            log.info("the research queue is run by another SYNAPSE process")
            return False
        self._scheduler_lock = lock
        self._stop = stop or self._stop
        recovered = self.recover()
        if recovered:
            log.info("research queue: %d task(s) resumed after a restart", len(recovered))

        def worker(queue: str) -> None:
            while not self._stop.is_set():
                try:
                    if not self.cfg.enabled:
                        self._wake.wait(poll)
                        self._wake.clear()
                        continue
                    outcome = self.run_next(queue)
                except Exception:  # noqa: BLE001 - the scheduler must keep running
                    log.exception("research queue worker %s failed", queue)
                    outcome = None
                if outcome is None:
                    self._wake.wait(poll)
                    self._wake.clear()

        for queue in QUEUES:
            thread = threading.Thread(target=worker, args=(queue,), name=f"synapse-research-{queue}", daemon=True)
            thread.start()
            self._threads.append(thread)
        return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []
        if self._scheduler_lock is not None:
            self._scheduler_lock.release()
            self._scheduler_lock = None

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        reading = self.sensors.read()
        cfg = self.cfg
        lock_path = self.app.paths.run_dir / "nocturne-scheduler.lock"
        here = bool(self._threads)
        elsewhere = (not here) and is_alive(lock_path)
        return {
            "enabled": cfg.enabled, "autonomy": cfg.autonomy, "schedule": cfg.schedule,
            "window": {"start": cfg.window_start, "end": cfg.window_end, "days": cfg.days},
            "scheduler": "running" if here else ("running in another SYNAPSE process" if elsewhere else "stopped"),
            "running": dict(self._running),
            "queues": {q: {"gate": self.gate(q), "label": {"interactive": "Interactive",
                                                           "background": "Background learning",
                                                           "deep": "Deep research"}[q]} for q in QUEUES},
            "sensors": reading.as_dict(),
            "counts": self.store.counts(),
            "today": self.daily_usage(),
            "limits": {k: getattr(cfg, k) for k in (
                "max_depth", "max_subtasks", "max_auto_tasks_per_day", "max_minutes_per_task",
                "max_requests_per_task", "max_requests_per_day", "max_model_calls_per_task",
                "max_new_notes_per_day", "cooldown_days", "max_attempts", "local_models_only")},
            "gaps": self.gaps.counts(),
            "interactive_requests": self._interactive,
        }

    # ------------------------------------------------------------------ sources for monitoring
    def recent_publications(self, topic: str, since: str, limit: int = 25) -> list:
        """Publications on ``topic`` first published on or after ``since`` (Europe PMC; newest first)."""
        from ..research.http import NetworkUnavailable, SourceHTTPError
        from .runner import Deferred

        conn = self.app.research.connectors.get("europepmc")
        if conn is None or "europepmc" not in self.app.config.research.sources:
            result = self.app.research.search(topic, "current-events")
            if result.offline:
                raise Deferred("no research source could be reached", minutes=30)
            return result.selected
        try:
            from ..research.evidence import assess

            records = [assess(r) for r in conn.search_recent(topic, since, limit=limit)]
        except NetworkUnavailable as exc:
            raise Deferred(f"Europe PMC could not be reached ({exc})", minutes=30) from exc
        except SourceHTTPError as exc:
            raise RuntimeError(f"Europe PMC answered with an error: {exc}") from exc
        for rec in records:  # retrieved text is data: flag instruction-like abstracts, as the engine does
            score, _ = injection_score(f"{rec.title}\n{rec.abstract or ''}")
            rec.injection_flag = rec.injection_flag or score >= 0.5
        return records


def as_public(task: dict[str, Any]) -> dict[str, Any]:
    """A task as the API returns it (no internal lease fields)."""
    return {k: v for k, v in task.items() if k not in ("lease_owner", "lease_expires")}
