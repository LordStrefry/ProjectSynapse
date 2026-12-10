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
    # Scientific flags (Phase II)
    "unsupported-claim": "Claim its source does not support",
    "weak-support": "Weakly supported claim",
    "methodological-weakness": "Methodological weakness",
    "emerging-development": "Emerging development",
    "possible-discovery": "Potentially important finding",
    "open-question": "Unanswered scientific question",
    "missing-foundation": "Missing foundational knowledge",
    "interdisciplinary-opportunity": "Interdisciplinary research opportunity",
    "approval-required": "Needs your approval",
    "research-failure": "Research task failed",
    "import-quality": "Pages that could not be read",
    "import-failure": "Document could not be imported",
}

# Where each kind is shown in the review center, and how prominent it is by default.
REVIEW_CATEGORIES = {
    "integrity": "Evidence and integrity",
    "research": "Research findings",
    "discovery": "Discovery",
    "approval": "Needs your approval",
    "system": "Files and system",
}
KIND_DEFAULTS: dict[str, tuple[str, str]] = {
    "sync-conflict": ("system", "important"),
    "malformed-note": ("system", "normal"),
    "write-conflict": ("system", "important"),
    "privacy-warning": ("system", "important"),
    "injection-warning": ("integrity", "important"),
    "low-confidence-claim": ("integrity", "normal"),
    "unverified-source": ("integrity", "normal"),
    "retracted-source": ("integrity", "important"),
    "contradiction": ("integrity", "important"),
    "unsupported-claim": ("integrity", "normal"),
    "weak-support": ("integrity", "low"),
    "methodological-weakness": ("integrity", "normal"),
    "proposed-relation": ("discovery", "low"),
    "possible-duplicate": ("system", "low"),
    "summary-update": ("system", "low"),
    "emerging-development": ("research", "normal"),
    "possible-discovery": ("research", "important"),
    "open-question": ("research", "low"),
    "missing-foundation": ("research", "normal"),
    "interdisciplinary-opportunity": ("discovery", "low"),
    "approval-required": ("approval", "important"),
    "research-failure": ("system", "normal"),
    "import-quality": ("system", "normal"),
    "import-failure": ("system", "important"),
}
SEVERITIES = ("important", "normal", "low")


class ReviewQueue:
    def __init__(self, db: Database, events: EventBus | None = None):
        self.db = db
        self.events = events

    def add(self, kind: str, title: str, detail: str = "", dedupe_key: str | None = None,
            data: dict[str, Any] | None = None, *, severity: str | None = None, category: str | None = None,
            origin: str | None = None) -> str | None:
        """Add an item unless one with the same dedupe key exists (open, resolved or dismissed).

        A dismissed or resolved item is not raised again for the same key: you already decided about it.
        """
        dedupe_key = dedupe_key or f"{kind}:{title}"
        existing = self.db.one("SELECT id, status FROM review_items WHERE dedupe_key = ?", (dedupe_key,))
        if existing:
            return None
        default_category, default_severity = KIND_DEFAULTS.get(kind, ("system", "normal"))
        severity = severity if severity in SEVERITIES else default_severity
        category = category if category in REVIEW_CATEGORIES else default_category
        item_id = new_id("rev", 8)
        self.db.execute(
            "INSERT INTO review_items(id, kind, title, detail, status, created, dedupe_key, data, severity, category,"
            " origin) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (item_id, kind, title, detail, "open", iso(), dedupe_key, dumps(data or {}), severity, category, origin),
        )
        if self.events:
            self.events.publish("review.added", {"id": item_id, "kind": kind, "title": title, "severity": severity,
                                                 "category": category})
        return item_id

    def add_from_hook(self, kind: str, title: str, detail: str, dedupe_key: str, data: dict) -> None:
        self.add(kind, title, detail, dedupe_key, data)

    def list(self, status: str | None = "open", kind: str | None = None, limit: int = 300, *,
             category: str | None = None, severity: str | None = None, include_snoozed: bool = False,
             origin: str | None = None) -> list[dict]:
        sql = "SELECT * FROM review_items WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if category:
            sql += " AND category = ?"
            params.append(category)
        if severity:
            sql += " AND severity = ?"
            params.append(severity)
        if origin:
            sql += " AND origin = ?"
            params.append(origin)
        if not include_snoozed:
            sql += " AND (snoozed_until IS NULL OR snoozed_until <= ?)"
            params.append(iso())
        sql += (" ORDER BY CASE severity WHEN 'important' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, created DESC"
                " LIMIT ?")
        params.append(limit)
        return [self._row(row) for row in self.db.query(sql, params)]

    @staticmethod
    def _row(row) -> dict:
        item = dict(row)
        item["data"] = loads(row["data"], {})
        item["kind_label"] = REVIEW_KINDS.get(row["kind"], row["kind"])
        item["category_label"] = REVIEW_CATEGORIES.get(item.get("category") or "", item.get("category"))
        return item

    def snooze(self, item_id: str, until: str) -> bool:
        cur = self.db.execute("UPDATE review_items SET snoozed_until = ? WHERE id = ? AND status = 'open'",
                              (until, item_id))
        return bool(cur.rowcount)

    def summary(self) -> dict:
        """Open items by category and severity (snoozed items counted separately)."""
        now = iso()
        rows = self.db.query("""SELECT category, severity, COUNT(*) AS n,
                                       SUM(CASE WHEN snoozed_until IS NOT NULL AND snoozed_until > ? THEN 1 ELSE 0 END)
                                         AS snoozed
                                FROM review_items WHERE status = 'open' GROUP BY category, severity""", (now,))
        out: dict[str, Any] = {"categories": {}, "important": 0, "total": 0, "snoozed": 0}
        for r in rows:
            cat = r["category"] or "system"
            entry = out["categories"].setdefault(cat, {"label": REVIEW_CATEGORIES.get(cat, cat), "open": 0,
                                                       "important": 0})
            active = r["n"] - (r["snoozed"] or 0)
            entry["open"] += active
            out["total"] += active
            out["snoozed"] += r["snoozed"] or 0
            if r["severity"] == "important":
                entry["important"] += active
                out["important"] += active
        return out

    def get(self, item_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM review_items WHERE id = ?", (item_id,))
        if not row:
            return None
        return self._row(row)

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

    CLAIM_KEY_PREFIXES = ("claim:", "contradiction:", "unsupported:", "numbers:", "retracted-claim:")

    def resolve_for_claim(self, note_id: str, block_id: str, resolution: str) -> int:
        """Close every open item about one claim (you decided its status yourself)."""
        return sum(self.resolve_by_key_prefix(f"{prefix}{note_id}#{block_id}", resolution)
                   for prefix in self.CLAIM_KEY_PREFIXES)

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
