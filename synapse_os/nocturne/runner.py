"""Running one research task: checkpointed stages, limits, and what happens when something stops it.

A task runs as a sequence of named stages. Each stage's result is saved in the task's checkpoint as soon as the
stage finishes, so a task stopped part-way (SYNAPSE closed, the computer shut down, you paused it, the computer got
busy) resumes at the first unfinished stage instead of starting again.

Between stages the runner checks, in this order: whether you cancelled or paused the task; whether it has used its
time; whether you are using SYNAPSE (questions you ask yourself go first); and, for background and deep research,
whether the schedule and the computer's load still allow it. A busy computer *defers* the task (it goes back to the
queue, and the attempt is not counted as a failure). An error is a failed attempt: the task is retried later with
exponential backoff, and fails for good after its maximum number of attempts.
"""

from __future__ import annotations

import logging
import time
import traceback
from datetime import timedelta
from typing import Any, Callable

from ..ai.router import ModelBudget, model_budget
from ..research.http import RequestBudget, request_budget
from ..util import iso, truncate, utcnow
from .store import ACTIVE

log = logging.getLogger(__name__)

BACKOFF_MINUTES = (2, 10, 45, 180)
RUNNABLE = ACTIVE | {"queued", "monitoring", "waiting"}


class TaskStopped(Exception):
    """The task stops for now (not an error)."""


class Paused(TaskStopped):
    pass


class Cancelled(TaskStopped):
    pass


class Deferred(TaskStopped):
    def __init__(self, reason: str, minutes: float = 3.0):
        super().__init__(reason)
        self.reason = reason
        self.minutes = minutes


class LimitReached(TaskStopped):
    """The task used its time or another limit: it finishes with what it has."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class TaskContext:
    def __init__(self, service, task: dict, owner: str):
        self.service = service
        self.app = service.app
        self.store = service.store
        self.task = task
        self.id = task["id"]
        self.owner = owner
        self.cfg = self.app.config.nocturne
        self.checkpoint: dict[str, Any] = dict(task["checkpoint"] or {})
        self.checkpoint.setdefault("stages", {})
        self.checkpoint.setdefault("flags", [])
        self.usage: dict[str, Any] = {"requests": 0, "model_calls": 0, "seconds": 0.0, "notes_created": 0,
                                      "sources_added": 0, "claims_checked": 0, **(task["usage"] or {})}
        budget = task["budget"] or {}
        self.requests = RequestBudget(budget.get("max_requests"), used=int(self.usage["requests"]))
        self.models = ModelBudget(budget.get("max_model_calls"), local_only=budget.get("local_only", True),
                                  used=int(self.usage["model_calls"]))
        self.max_seconds = float(budget.get("max_minutes") or self.cfg.max_minutes_per_task) * 60
        self.started = time.monotonic()
        self._seconds_at_start = float(self.usage["seconds"])
        self.yielded = 0.0  # seconds spent giving way to you; not counted against the time limit

    # ------------------------------------------------------------------ helpers for handlers
    @property
    def forced(self) -> bool:
        return bool(self.checkpoint.get("force"))

    @property
    def elapsed(self) -> float:
        return self._seconds_at_start + (time.monotonic() - self.started) - self.yielded

    def check(self, *, gate: bool = True) -> None:
        """Stop here if the task was paused or cancelled, used its time, or must give way."""
        self.store.renew(self.id, self.owner)
        row = self.store.get(self.id)
        if row is None or row["state"] == "cancelled":
            raise Cancelled("cancelled")
        if row["state"] == "paused":
            raise Paused("paused")
        if self.elapsed > self.max_seconds:
            raise LimitReached(f"stopped at its time limit ({self.max_seconds / 60:.0f} min)")
        self.service.wait_for_interactive(self)
        if gate and not self.forced:
            verdict = self.service.gate(self.task["queue"])
            if not verdict["ok"]:
                why = "; ".join(r["detail"] for r in verdict["reasons"] if not r["ok"])
                raise Deferred(why)

    def stage(self, name: str, state: str, message: str, fn: Callable[[], Any]) -> Any:
        """Run a stage once. Its result (JSON) is checkpointed; a resumed task skips stages already done."""
        stages = self.checkpoint["stages"]
        if name in stages:
            return stages[name]
        self.check()
        self.set_state(state, message)
        with request_budget(self.requests), model_budget(self.models):
            result = fn()
        stages[name] = result
        self.save()
        return result

    def set_state(self, state: str, message: str) -> None:
        row = self.store.get(self.id)
        if row and (row["state"] != state or row["message"] != message):
            self.store.set_state(self.id, state, message, only_from=RUNNABLE)

    def progress(self, fraction: float, message: str | None = None) -> None:
        self.store.update(self.id, progress=round(max(0.0, min(1.0, fraction)), 3),
                          **({"message": message} if message else {}))

    def note(self, message: str) -> None:
        self.store.event(self.id, "note", None, message)

    def add_usage(self, **counts: float) -> None:
        for key, value in counts.items():
            self.usage[key] = self.usage.get(key, 0) + value

    def flag(self, kind: str, title: str, detail: str, *, data: dict | None = None, severity: str | None = None,
             category: str | None = None, key: str | None = None) -> str | None:
        """Raise a finding for the review center (it does not interrupt you)."""
        item_id = self.app.review.add(kind, truncate(title, 160), detail,
                                      dedupe_key=key or f"task:{self.id}:{kind}:{truncate(title, 80)}",
                                      data={"task_id": self.id, "task_title": self.task["title"], **(data or {})},
                                      severity=severity, category=category, origin="research-queue")
        if item_id:
            self.checkpoint["flags"].append({"id": item_id, "kind": kind, "title": truncate(title, 160),
                                             "severity": severity})
            self.store.event(self.id, "flag", None, f"Flagged: {truncate(title, 160)}", {"review_id": item_id,
                                                                                       "kind": kind})
        return item_id

    def save(self) -> None:
        self.usage["requests"] = self.requests.used
        self.usage["model_calls"] = self.models.used
        self.usage["seconds"] = round(self.elapsed, 1)
        self.store.update(self.id, checkpoint=self.checkpoint, usage=self.usage)


def execute(service, task: dict, owner: str) -> str:
    """Run (or continue) a leased task. Returns the state it ends in."""
    from .handlers import handler_for

    store = service.store
    ctx = TaskContext(service, task, owner)
    handler = handler_for(task["kind"])
    first_run = task["state"] in ("queued", "monitoring") and not ctx.checkpoint["stages"]
    store.update(task["id"], last_run=iso(), **({"started": task["started"] or iso(), "runs": task["runs"] + 1}
                                                 if first_run else {}))
    try:
        if task["state"] == "waiting":
            outcome = handler.finish(ctx)
        else:
            outcome = handler.run(ctx)
        ctx.save()
        if outcome == "waiting":
            open_children = store.open_children(task["id"])
            store.set_state(task["id"], "waiting", f"Waiting for {open_children} sub-task(s)", only_from=RUNNABLE)
            store.release(task["id"], owner)
            return "waiting"
        return service.finish(ctx)
    except Paused:
        ctx.save()
        store.release(task["id"], owner)
        return "paused"
    except Cancelled:
        ctx.save()
        store.release(task["id"], owner)
        return "cancelled"
    except Deferred as stop:
        ctx.save()
        when = iso(utcnow() + timedelta(minutes=stop.minutes))
        # A task that was waiting for its sub-tasks goes back to waiting; anything else back to the queue.
        back = "waiting" if task["state"] == "waiting" else ("monitoring" if task["state"] == "monitoring" and
                                                             not ctx.checkpoint["stages"] else "queued")
        store.set_state(task["id"], back, f"Waiting: {stop.reason}", only_from=RUNNABLE, next_attempt=when,
                        **({"scheduled_for": when} if back == "monitoring" else {}))
        store.release(task["id"], owner)
        return "deferred"
    except LimitReached as stop:
        ctx.save()
        ctx.note(f"Finished early: {stop.reason}")
        return service.finish(ctx, partial=stop.reason)
    except Exception as exc:  # noqa: BLE001 - a failing task must never stop the queue
        log.warning("research task %s failed: %s", task["id"], exc)
        ctx.save()
        return service.fail(ctx, exc, traceback.format_exc(limit=6))
