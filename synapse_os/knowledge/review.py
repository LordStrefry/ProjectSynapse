"""Review queue: low-confidence claims, proposed relationships, duplicates, conflicts, flagged sources.

Items live in the database (with a dedupe key so the same problem is not reported twice) and are
mirrored into ``13 - Review Queue/Review Queue.md`` for visibility inside Obsidian.
"""

from __future__ import annotations

from typing import Any

from ..db import Database
from ..events import EventBus
from ..util import dumps, iso, loads, new_id

REVIEW_KINDS = {
    "sync-conflict": "Sync conflict",
    "malformed-note": "Unreadable note",
    "low-confidence-claim": "Low-confidence claim",
    "proposed-relation": "Proposed relationship",
    "possible-duplicate": "Possible duplicate",
    "contradiction": "Conflicting evidence",
    "unverified-source": "Unverifiable citation",
    "retracted-source": "Retracted source",
    "injection-warning": "Suspicious instructions in content",
    "privacy-warning": "Possible sensitive data",
    "write-conflict": "Edit conflict",
    "summary-update": "Suggested summary update",
}


class ReviewQueue:
    def __init__(self, db: Database, events: EventBus | None = None):
        self.db = db
        self.events = events

    def add(self, kind: str, title: str, detail: str = "", dedupe_key: str | None = None,
            data: dict[str, Any] | None = None) -> str | None:
        dedupe_key = dedupe_key or f"{kind}:{title}"
        existing = self.db.one("SELECT id, status FROM review_items WHERE dedupe_key = ?", (dedupe_key,))
        if existing:
            return None
        item_id = new_id("rev", 8)
        self.db.execute(
            "INSERT INTO review_items(id, kind, title, detail, status, created, dedupe_key, data) VALUES(?,?,?,?,?,?,?,?)",
            (item_id, kind, title, detail, "open", iso(), dedupe_key, dumps(data or {})),
        )
        if self.events:
            self.events.publish("review.added", {"id": item_id, "kind": kind, "title": title})
        return item_id

    def add_from_hook(self, kind: str, title: str, detail: str, dedupe_key: str, data: dict) -> None:
        self.add(kind, title, detail, dedupe_key, data)

    def list(self, status: str | None = "open", kind: str | None = None, limit: int = 300) -> list[dict]:
        sql = "SELECT * FROM review_items WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY created DESC LIMIT ?"
        params.append(limit)
        out = []
        for row in self.db.query(sql, params):
            item = dict(row)
            item["data"] = loads(row["data"], {})
            item["kind_label"] = REVIEW_KINDS.get(row["kind"], row["kind"])
            out.append(item)
        return out

    def get(self, item_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM review_items WHERE id = ?", (item_id,))
        if not row:
            return None
        item = dict(row)
        item["data"] = loads(row["data"], {})
        return item

    def resolve(self, item_id: str, resolution: str, status: str = "resolved") -> bool:
        cur = self.db.execute(
            "UPDATE review_items SET status = ?, resolved = ?, resolution = ? WHERE id = ? AND status = 'open'",
            (status, iso(), resolution, item_id),
        )
        if cur.rowcount and self.events:
            self.events.publish("review.resolved", {"id": item_id, "status": status})
        return bool(cur.rowcount)

    def resolve_by_key_prefix(self, prefix: str, resolution: str) -> int:
        cur = self.db.execute(
            "UPDATE review_items SET status='resolved', resolved=?, resolution=? WHERE status='open' AND dedupe_key LIKE ?",
            (iso(), resolution, prefix + "%"),
        )
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT kind, COUNT(*) AS n FROM review_items WHERE status = 'open' GROUP BY kind")
        return {row["kind"]: row["n"] for row in rows}

    def render_markdown(self, limit: int = 200) -> str:
        items = self.list("open", limit=limit)
        if not items:
            return "_Nothing to review right now._\n"
        lines = []
        by_kind: dict[str, list[dict]] = {}
        for item in items:
            by_kind.setdefault(item["kind"], []).append(item)
        for kind, group in by_kind.items():
            lines.append(f"### {REVIEW_KINDS.get(kind, kind)} ({len(group)})")
            for item in group:
                note = item["data"].get("note_title") or item["data"].get("path") or ""
                link = f" — [[{note.rsplit('/', 1)[-1].removesuffix('.md')}]]" if note else ""
                lines.append(f"- {item['title']}{link}")
            lines.append("")
        return "\n".join(lines)
