"""Questions and notes captured on a phone while this computer could not be reached.

The installable web app keeps them on the phone and sends them here as soon as SYNAPSE answers again. Every
item carries an id made on the phone, so a batch that is sent twice (for example after a dropped connection)
never asks a question twice or creates a note twice.

Questions run as background jobs through the same pipeline as questions asked live, with the same cost and
privacy rules. A private question is answered in a private conversation, and its text is not written to the
queue table, so it leaves nothing behind once that conversation ends.
"""

from __future__ import annotations

import re

from .schema import NOTE_TYPES, PRIVACY_CLASSES
from .util import dumps, iso, loads, short_hash

MAX_ITEMS_PER_SYNC = 50
MAX_QUESTIONS_PER_SYNC = 20  # the rest stay on the phone and are sent with the next sync
CLIENT_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
LEVELS = ("beginner", "undergraduate", "graduate", "professional", "specialist")
QUESTION_FIELDS = ("agent", "mode", "level", "project", "research")
NOTE_TYPES_ALLOWED = tuple(t for t in NOTE_TYPES if t not in ("system", "conversation"))


class OfflineQueue:
    def __init__(self, app):
        self.app = app
        self.db = app.db

    @staticmethod
    def _row_id(device_id: str, client_id: str) -> str:
        return "oq_" + short_hash(f"{device_id}:{client_id}", 24)

    def sync(self, device, items: list[dict]) -> list[dict]:
        """Accept a batch from one device. Returns one result per item, in order."""
        results, questions = [], 0
        for item in items[:MAX_ITEMS_PER_SYNC]:
            client_id = str(item.get("id") or "")
            if not CLIENT_ID.match(client_id):
                results.append({"id": client_id[:64], "status": "rejected", "error": "Missing or malformed item id."})
                continue
            existing = self.db.one("SELECT * FROM offline_queue WHERE id = ?", (self._row_id(device.id, client_id),))
            if existing is not None:
                results.append(self._view(existing))
                continue
            kind = item.get("kind")
            if kind == "question" and questions >= MAX_QUESTIONS_PER_SYNC:
                results.append({"id": client_id, "status": "deferred",
                                "error": f"At most {MAX_QUESTIONS_PER_SYNC} queued questions are sent at a time; "
                                         "this one will be sent next time."})
                continue
            try:
                if kind == "question":
                    results.append(self._question(device, client_id, item))
                    questions += 1
                elif kind == "note":
                    results.append(self._note(device, client_id, item))
                elif kind == "research":
                    results.append(self._research(device, client_id, item))
                else:
                    raise ValueError("Unknown item kind (expected 'question', 'research' or 'note').")
            except PermissionError as exc:
                results.append({"id": client_id, "status": "refused", "error": str(exc)})
            except ValueError as exc:
                results.append({"id": client_id, "status": "rejected", "error": str(exc)})
        for item in items[MAX_ITEMS_PER_SYNC:]:
            results.append({"id": str(item.get("id") or "")[:64], "status": "deferred",
                            "error": "Too many items in one sync; this one will be sent next time."})
        return results

    def list(self, device, limit: int = 100) -> list[dict]:
        rows = self.db.query("SELECT * FROM offline_queue WHERE device_id = ? ORDER BY created DESC LIMIT ?",
                             (device.id, max(1, min(limit, 500))))
        return [self._view(r) for r in rows]

    # ------------------------------------------------------------------------------------------ items
    def _insert(self, device, client_id: str, kind: str, payload: dict, status: str, result: dict | None) -> dict:
        row_id = self._row_id(device.id, client_id)
        self.db.execute("INSERT INTO offline_queue(id, device_id, kind, payload, created, status, result) "
                        "VALUES(?,?,?,?,?,?,?)", (row_id, device.id, kind, dumps({"client_id": client_id, **payload}),
                                                  iso(), status, dumps(result) if result is not None else None))
        return self._view(self.db.one("SELECT * FROM offline_queue WHERE id = ?", (row_id,)))

    def _update(self, row_id: str, status: str, result: dict) -> None:
        row = self.db.one("SELECT result FROM offline_queue WHERE id = ?", (row_id,))
        merged = {**((loads(row["result"], None) or {}) if row else {}), **result}
        self.db.execute("UPDATE offline_queue SET status = ?, result = ? WHERE id = ?", (status, dumps(merged), row_id))
        if self.app.events:
            self.app.events.publish("offline.updated", {"id": row_id, "status": status})

    def _question(self, device, client_id: str, item: dict) -> dict:
        if not device.allows("ask"):
            raise PermissionError("This device is not allowed to ask questions.")
        question = str(item.get("question") or "").strip()
        if not question or len(question) > 8000:
            raise ValueError("A queued question must have between 1 and 8000 characters.")
        options = self._question_options(item)
        private = bool(item.get("private"))
        captured = _captured(item)
        # A private question's text is not stored: only the fact that one was queued, and its conversation.
        payload = {"private": True, "captured": captured} if private else \
            {"question": question, "captured": captured, **options}
        self._insert(device, client_id, "question", payload, "queued", None)
        row_id = self._row_id(device.id, client_id)

        def work(progress):
            progress(0.1, "Answering a question queued on " + (device.name or "a device"))
            try:
                result = self.app.assistant.ask(question, private=private, **options)
            except Exception as exc:  # noqa: BLE001 - recorded for the phone, then re-raised for the job record
                self._update(row_id, "failed", {"error": f"{type(exc).__name__}: {exc}"[:500]})
                raise
            conversation = result.get("conversation") or {}
            self._update(row_id, "answered", {"conversation_id": conversation.get("id"),
                                              "message_id": result.get("message_id"),
                                              "provider": (result.get("provider") or {}).get("provider_label"),
                                              "private": private})
            return {"conversation_id": conversation.get("id")}

        job = self.app.jobs.submit("offline-question", work, params={"queue_id": row_id},
                                   message="Queued question from " + (device.name or "a device"))
        # The job may already have finished (and recorded its answer); only a still-queued item gets the job id.
        self.db.execute("UPDATE offline_queue SET result = ? WHERE id = ? AND status = 'queued'",
                        (dumps({"job": job}), row_id))
        return self._view(self.db.one("SELECT * FROM offline_queue WHERE id = ?", (row_id,)))

    @staticmethod
    def _question_options(item: dict) -> dict:
        from .agents.registry import AGENTS
        from .research.engine import MODES

        options = {}
        agent = item.get("agent") or "core"
        if agent not in AGENTS:
            raise ValueError(f"Unknown agent '{agent}'.")
        options["agent"] = agent
        mode = item.get("mode")
        if mode not in (None, "auto") and mode not in MODES:
            raise ValueError(f"Unknown research mode '{mode}'.")
        if mode not in (None, "auto"):
            options["mode"] = mode
        level = item.get("level")
        if level is not None:
            if level not in LEVELS:
                raise ValueError(f"Unknown explanation level '{level}'.")
            options["level"] = level
        if item.get("research") is not None:
            options["research"] = bool(item["research"])
        if item.get("project"):
            options["project"] = str(item["project"])[:200]
        return options

    def _research(self, device, client_id: str, item: dict) -> dict:
        """A research request for the research queue (by default it runs in the next research window)."""
        from .nocturne.store import TaskError

        if not device.allows("ask"):
            raise PermissionError("This device is not allowed to submit research.")
        request = str(item.get("request") or item.get("question") or "").strip()
        if not 3 <= len(request) <= 4000:
            raise ValueError("A research request must have between 3 and 4000 characters.")
        when = item.get("when") or "tonight"
        try:
            out = self.app.nocturne.submit(request, kind=item.get("task_kind") or None, when=str(when)[:40],
                                           level=item.get("level") or None, project=item.get("project") or None,
                                           origin="phone", origin_ref=device.id)
        except TaskError as exc:
            raise ValueError(str(exc)) from exc
        task = out["task"]
        self.app.sentinel.audit(device.id, "task-submitted", task["id"], "queued offline: " + request[:180])
        return self._insert(device, client_id, "research", {"request": request, "captured": _captured(item)},
                            "queued", {"task_id": task["id"], "state": task["state"], "title": task["title"],
                                       "duplicate": out["duplicate"], "scheduled_for": task["scheduled_for"]})

    def _note(self, device, client_id: str, item: dict) -> dict:
        if not device.allows("write"):
            raise PermissionError("This device is not allowed to create notes.")
        title = str(item.get("title") or "").strip()
        body = str(item.get("body") or "")
        if not title or len(title) > 200:
            raise ValueError("A queued note needs a title of at most 200 characters.")
        if len(body) > 200_000:
            raise ValueError("A queued note may hold at most 200,000 characters.")
        note_type = item.get("type") or "note"
        if note_type not in NOTE_TYPES_ALLOWED:
            raise ValueError(f"Notes of type '{note_type}' cannot be created from a phone.")
        privacy = item.get("privacy")
        if privacy is not None and privacy not in PRIVACY_CLASSES:
            raise ValueError("Unknown privacy class.")
        raw_tags = item.get("tags") or []
        if not isinstance(raw_tags, list):
            raise ValueError("Tags must be a list.")
        tags = [re.sub(r"[^\w/\-]", "-", str(t).strip().lstrip("#"))[:60] for t in raw_tags if str(t).strip()]
        fm = {"tags": tags[:20], "created_by": "user", "status": "user-asserted", "captured": _captured(item),
              "captured_on": device.name or "phone"}
        ref = self.app.notes.create(note_type=note_type, title=title, frontmatter=fm, privacy=privacy,
                                    body_prefix=body or None)
        self.app.sentinel.audit(device.id, "note-created", ref.path, "queued offline")
        return self._insert(device, client_id, "note", {"title": title, "captured": fm["captured"]}, "created",
                            {"note_id": ref.id, "path": ref.path, "title": ref.title})

    @staticmethod
    def _view(row) -> dict:
        payload = loads(row["payload"], {})
        out = {"id": payload.get("client_id"), "kind": row["kind"], "status": row["status"], "received": row["created"],
               "captured": payload.get("captured"), "result": loads(row["result"], None)}
        if row["kind"] == "question":
            out["question"] = payload.get("question")  # absent for private questions
            out["private"] = bool(payload.get("private"))
        elif row["kind"] == "research":
            out["request"] = payload.get("request")
        else:
            out["title"] = payload.get("title")
        return out


def _captured(item: dict) -> str | None:
    value = str(item.get("captured") or "")
    return value[:40] if re.fullmatch(r"\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:?\d{2})?", value) else None
