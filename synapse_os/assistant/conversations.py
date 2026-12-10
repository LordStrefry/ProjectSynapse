"""Conversations: episodic memory and working memory.

* A normal conversation is stored twice: as rows in SQLite (fast listing, full-text search over
  messages) and as a Markdown note in ``04 - Conversations/<year>/`` holding the full transcript,
  conclusions, links to the concepts it touched and footnotes to its sources. The note is the durable
  record; it survives without the database.
* A **private** conversation exists only in this process's memory. It is never written to the vault
  or the database, never indexed, and disappears when it expires or SYNAPSE restarts. Research
  requests made from it are logged without their query text and are not cached.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from ..util import dumps, iso, loads, new_id, truncate

PRIVATE_TTL_SECONDS = 12 * 3600


class ConversationNotFound(LookupError):
    pass


@dataclass
class PrivateConversation:
    id: str
    title: str
    agent: str
    mode: str
    created: str
    updated: str
    project_id: str | None = None
    messages: list[dict] = field(default_factory=list)
    touched: float = field(default_factory=time.monotonic)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "agent": self.agent, "mode": self.mode, "private": True,
                "created": self.created, "updated": self.updated, "note_id": None, "note_path": None,
                "project_id": self.project_id, "summary": None, "archived": False, "message_count": len(self.messages)}


class ConversationService:
    def __init__(self, app):
        self.app = app
        self._private: dict[str, PrivateConversation] = {}
        self._lock = threading.Lock()

    @property
    def db(self):
        return self.app.db

    # ------------------------------------------------------------------ lifecycle
    def create(self, *, title: str | None = None, agent: str = "core", mode: str = "standard", private: bool = False,
               project_id: str | None = None) -> dict:
        now = iso()
        cid = new_id("cnv")
        title = truncate(title or "New conversation", 120)
        if private:
            with self._lock:
                self._expire()
                self._private[cid] = PrivateConversation(cid, title, agent, mode, now, now, project_id)
            return self._private[cid].as_dict()
        self.db.execute(
            "INSERT INTO conversations(id, title, created, updated, agent, mode, private, project_id) VALUES(?,?,?,?,?,?,0,?)",
            (cid, title, now, now, agent, mode, project_id))
        return self.get(cid)

    def import_conversation(self, *, title: str, messages: list[dict], created: str | None, origin: str,
                            project_id: str | None = None) -> str:
        """Store a conversation exported from another assistant, keeping its original timestamps.

        ``messages`` are ``{"role", "text", "created"}`` dicts. Imported conversations are episodic memory
        only: nothing in them is treated as evidence (they are AI output from elsewhere).
        """
        cid = new_id("cnv")
        start = created or iso()
        last = start
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO conversations(id, title, created, updated, agent, mode, private, project_id) "
                "VALUES(?,?,?,?,?,?,0,?)", (cid, truncate(title or "Imported conversation", 120), start, start,
                                            "imported", "imported", project_id))
            for msg in messages:
                ts = msg.get("created") or last
                last = max(last, ts)
                mid = new_id("msg", 12)
                self.db.execute(
                    "INSERT INTO messages(id, conversation_id, role, content, created, agent, provider, model, meta) "
                    "VALUES(?,?,?,?,?,?,?,?,?)", (mid, cid, msg["role"], msg["text"], ts, None, origin, None,
                                                  dumps({"imported": origin})))
                self.db.execute("INSERT INTO messages_fts(message_id, conversation_id, content) VALUES(?,?,?)",
                                (mid, cid, msg["text"]))
            self.db.execute("UPDATE conversations SET updated = ? WHERE id = ?", (last, cid))
        return cid

    def _expire(self) -> None:
        cutoff = time.monotonic() - PRIVATE_TTL_SECONDS
        for cid in [k for k, v in self._private.items() if v.touched < cutoff]:
            del self._private[cid]

    def is_private(self, cid: str) -> bool:
        return cid in self._private

    def get(self, cid: str) -> dict:
        with self._lock:
            private = self._private.get(cid)
            if private is not None:
                private.touched = time.monotonic()
                return private.as_dict()
        row = self.db.one("SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count "
                          "FROM conversations c WHERE c.id = ?", (cid,))
        if row is None:
            raise ConversationNotFound(cid)
        out = dict(row)
        out["private"] = bool(out["private"])
        out["archived"] = bool(out["archived"])
        return out

    def list(self, *, limit: int = 50, offset: int = 0, include_archived: bool = False, query: str | None = None,
             include_private: bool = True) -> list[dict]:
        out: list[dict] = []
        if include_private and offset == 0:
            with self._lock:
                self._expire()
                out.extend(p.as_dict() for p in sorted(self._private.values(), key=lambda p: p.updated, reverse=True))
        sql = ("SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count "
               "FROM conversations c WHERE 1=1")
        params: list = []
        if not include_archived:
            sql += " AND c.archived = 0"
        if query:
            sql += " AND (c.title LIKE ? OR c.summary LIKE ?)"
            params += [f"%{query}%", f"%{query}%"]
        sql += " ORDER BY c.updated DESC LIMIT ? OFFSET ?"
        params += [limit, offset]
        for row in self.db.query(sql, params):
            item = dict(row)
            item["private"] = bool(item["private"])
            item["archived"] = bool(item["archived"])
            out.append(item)
        return out

    def messages(self, cid: str, limit: int = 500) -> list[dict]:
        with self._lock:
            private = self._private.get(cid)
            if private is not None:
                return [dict(m) for m in private.messages[-limit:]]
        self.get(cid)
        rows = self.db.query("SELECT * FROM messages WHERE conversation_id = ? ORDER BY created, rowid LIMIT ?", (cid, limit))
        return [{**dict(r), "meta": loads(r["meta"], {})} for r in rows]

    def recent_turns(self, cid: str, max_turns: int = 6) -> list[dict]:
        msgs = self.messages(cid)
        return [{"role": m["role"], "content": m["content"]} for m in msgs[-max_turns * 2:]]

    def add_message(self, cid: str, role: str, content: str, *, agent: str | None = None, provider: str | None = None,
                    model: str | None = None, meta: dict | None = None) -> str:
        mid = new_id("msg", 12)
        now = iso()
        with self._lock:
            private = self._private.get(cid)
            if private is not None:
                private.messages.append({"id": mid, "conversation_id": cid, "role": role, "content": content,
                                         "created": now, "agent": agent, "provider": provider, "model": model,
                                         "meta": meta or {}})
                private.updated = now
                private.touched = time.monotonic()
                return mid
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO messages(id, conversation_id, role, content, created, agent, provider, model, meta) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (mid, cid, role, content, now, agent, provider, model, dumps(meta or {})))
            self.db.execute("INSERT INTO messages_fts(message_id, conversation_id, content) VALUES(?,?,?)",
                            (mid, cid, content))
            self.db.execute("UPDATE conversations SET updated = ? WHERE id = ?", (now, cid))
        return mid

    def update_message_meta(self, mid: str, extra: dict) -> bool:
        """Merge ``extra`` into a message's metadata (CORTEX adds its appraisal after the answer is saved)."""
        with self._lock:
            for conv in self._private.values():
                for msg in conv.messages:
                    if msg["id"] == mid:
                        msg["meta"] = {**(msg.get("meta") or {}), **extra}
                        return True
        row = self.db.one("SELECT meta FROM messages WHERE id = ?", (mid,))
        if row is None:
            return False
        self.db.execute("UPDATE messages SET meta = ? WHERE id = ?", (dumps({**(loads(row["meta"], {}) or {}), **extra}), mid))
        return True

    def update(self, cid: str, **fields) -> None:
        allowed = {"title", "summary", "note_path", "note_id", "agent", "mode", "archived", "project_id"}
        values = {k: v for k, v in fields.items() if k in allowed}
        if not values:
            return
        with self._lock:
            private = self._private.get(cid)
            if private is not None:
                for k, v in values.items():
                    if hasattr(private, k):
                        setattr(private, k, v)
                return
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"UPDATE conversations SET {sets}, updated = ? WHERE id = ?", (*values.values(), iso(), cid))

    def delete(self, cid: str, *, delete_note: bool = True) -> dict:
        """Delete a conversation and its derived records. The note goes to SYNAPSE's recoverable trash."""
        with self._lock:
            if self._private.pop(cid, None) is not None:
                return {"deleted": cid, "private": True, "note": None}
        conv = self.get(cid)
        note_path = None
        if delete_note and conv.get("note_id"):
            try:
                row = self.app.notes.get_row(conv["note_id"])
                note_path = row["path"]
                self.app.fs.delete_to_trash(row["path"], actor="user")
                self.app.indexer.index_path(row["path"])
            except LookupError:
                pass
        with self.db.transaction():
            self.db.execute("DELETE FROM messages_fts WHERE conversation_id = ?", (cid,))
            self.db.execute("DELETE FROM messages WHERE conversation_id = ?", (cid,))
            self.db.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            self.db.execute("UPDATE research_sessions SET conversation_id = NULL WHERE conversation_id = ?", (cid,))
        self.app.sentinel.audit("user", "delete-conversation", cid, f"note: {note_path or '-'}")
        return {"deleted": cid, "private": False, "note": note_path}
