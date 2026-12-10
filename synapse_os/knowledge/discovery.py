"""The discovery dashboard: suggestions worked out from your own knowledge, on this computer.

Suggestions come only from local analysis: possible connections between notes (from the graph), notes you refer
to but have not written, open questions, AI-generated claims that nobody has checked, conflicting evidence, and
neighbouring topics of the disciplines you work in most. Nothing is researched on the internet until you approve
a suggestion; approving one starts a research job for its question, under the usual cost and privacy rules.

Dismissing a suggestion, or saying whether it was useful, adjusts interest weights (per discipline, discipline
group and kind of suggestion), so later suggestions fit your interests better. A dismissed suggestion is never
offered again.
"""

from __future__ import annotations

import math
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from ..util import dumps, iso, loads, new_id, normalize_name, truncate
from .taxonomy import DOMAINS, domain_group, domain_label

KINDS = {
    "connection": "Possible connection",
    "gap": "Missing note",
    "question": "Open question",
    "verify": "Claim to check",
    "contradiction": "Conflicting evidence",
    "explore": "Topic to explore",
}
STATUSES = ("new", "approved", "researching", "researched", "dismissed", "stale", "failed")
OPEN = ("new", "stale", "failed")  # a suggestion in one of these states can still be approved
UNCHECKED = ("ai-generated", "unverified")
MAX_PER_KIND = {"connection": 25, "gap": 15, "question": 15, "verify": 15, "contradiction": 10, "explore": 8}


class DiscoveryService:
    def __init__(self, app):
        self.app = app
        self.db = app.db
        self._refresh_lock = threading.Lock()

    # ------------------------------------------------------------------------------------------ interests
    def weights(self) -> dict[str, float]:
        return {r["key"]: r["weight"] for r in self.db.query("SELECT key, weight FROM interest_weights")}

    def _adjust(self, keys: list[str], delta: float) -> None:
        now = iso()
        with self.db.transaction():
            for key in dict.fromkeys(keys):
                row = self.db.one("SELECT weight FROM interest_weights WHERE key = ?", (key,))
                weight = max(-1.0, min(1.0, (row["weight"] if row else 0.0) + delta))
                self.db.execute("INSERT OR REPLACE INTO interest_weights(key, weight, updated) VALUES(?,?,?)",
                                (key, round(weight, 4), now))

    @staticmethod
    def _keys(kind: str, domains: list[str | None]) -> list[str]:
        keys = [f"kind:{kind}"]
        for d in domains:
            if d:
                keys += [f"domain:{d}", f"group:{domain_group(d)}"]
        return keys

    def _personal_score(self, base: float, keys: list[str], weights: dict[str, float]) -> float:
        known = [weights[k] for k in keys if k in weights]
        factor = 1.0 + 0.6 * (sum(known) / len(known)) if known else 1.0
        return round(max(0.01, min(1.0, base * factor)), 4)

    # ------------------------------------------------------------------------------------------ candidates
    def _candidates(self) -> list[dict]:
        out: list[dict] = []
        graph = self.app.graph

        for s in graph.suggest_links(limit=MAX_PER_KIND["connection"] * 2):
            a, b = s["a"], s["b"]
            first, second = sorted([a, b], key=lambda x: x["id"])
            out.append({
                "kind": "connection", "dedupe_key": f"connection:{first['id']}:{second['id']}",
                "title": f"{a['title']} ↔ {b['title']}",
                "description": f"These notes may be related: {s['why']}. This is a hypothesis drawn from your own "
                               "notes, not an established relationship.",
                "question": f"What is the relationship, if any, between {a['title']} and {b['title']}?",
                "score": s["score"], "domains": [a["domain"], b["domain"]],
                "data": {"a": a, "b": b, "shared": s["shared"], "similarity": s["similarity"],
                         "similarity_model": s["similarity_model"], "interdisciplinary": s["interdisciplinary"]},
            })

        stats = graph.stats()
        for missing in stats["missing_notes"]:
            if missing["references"] < 2:
                continue
            name = missing["name"]
            referrers = [r["src_id"] for r in self.db.query(
                "SELECT DISTINCT src_id FROM links WHERE dst_id IS NULL AND lower(dst_name) = lower(?) LIMIT 10",
                (name,))]
            domains = [r["domain"] for r in self.db.query(
                f"SELECT domain FROM notes WHERE id IN ({','.join('?' * len(referrers))})", tuple(referrers))] \
                if referrers else []
            out.append({
                "kind": "gap", "dedupe_key": f"gap:{normalize_name(name)}",
                "title": f"“{name}” is mentioned in {missing['references']} notes but has no note of its own",
                "description": "Writing or researching it would connect the notes that already refer to it.",
                "question": f"What is {name}, and how does it relate to the notes that mention it?",
                "score": min(0.9, 0.3 + 0.1 * missing["references"]), "domains": domains[:3],
                "data": {"name": name, "referenced_by": referrers},
            })

        for q in self.db.query(
                "SELECT q.id, q.text, q.note_id, n.title, n.domain, n.importance, n.updated FROM questions q "
                "JOIN notes n ON n.id = q.note_id WHERE q.answered = 0 AND n.type != 'system' "
                "ORDER BY COALESCE(n.importance, 0) DESC, n.updated DESC LIMIT ?", (MAX_PER_KIND["question"],)):
            out.append({
                "kind": "question", "dedupe_key": f"question:{q['id']}",
                "title": truncate(q["text"], 160), "description": f"An open question in “{q['title']}”.",
                "question": q["text"], "score": 0.35 + 0.05 * min(5, q["importance"] or 0), "domains": [q["domain"]],
                "data": {"note_id": q["note_id"], "note_title": q["title"], "question_id": q["id"]},
            })

        marks = ",".join("?" * len(UNCHECKED))
        for c in self.db.query(
                f"SELECT c.id, c.text, c.status, c.confidence, c.note_id, n.title, n.domain, n.importance "
                f"FROM claims c JOIN notes n ON n.id = c.note_id WHERE c.status IN ({marks}) "
                f"ORDER BY COALESCE(n.importance, 0) DESC, COALESCE(c.confidence, 0.5) ASC LIMIT ?",
                (*UNCHECKED, MAX_PER_KIND["verify"])):
            out.append({
                "kind": "verify", "dedupe_key": f"verify:{c['id']}",
                "title": truncate(c["text"], 160),
                "description": f"A claim in “{c['title']}” that was generated by AI and has not been checked against "
                               "sources" + (f" (confidence {c['confidence']:.2f})." if c["confidence"] is not None
                                            else "."),
                "question": f"What does the evidence say about this claim: {c['text']}",
                "score": 0.3 + 0.3 * (1 - (c["confidence"] if c["confidence"] is not None else 0.5)),
                "domains": [c["domain"]], "data": {"note_id": c["note_id"], "note_title": c["title"],
                                                   "claim_id": c["id"], "status": c["status"]},
            })

        for e in self.db.query(
                "SELECT l.id, l.src_id, l.dst_id, s.title AS a, d.title AS b, s.domain AS da, d.domain AS db "
                "FROM links l JOIN notes s ON s.id = l.src_id JOIN notes d ON d.id = l.dst_id "
                "WHERE l.rel = 'contradicts' AND COALESCE(l.status, '') != 'rejected' LIMIT ?",
                (MAX_PER_KIND["contradiction"],)):
            out.append({
                "kind": "contradiction", "dedupe_key": f"contradiction:{e['src_id']}:{e['dst_id']}",
                "title": f"{e['a']} contradicts {e['b']}",
                "description": "Your notes record conflicting evidence. Both positions are kept until the evidence "
                               "settles it.",
                "question": f"What does the current evidence say about {e['a']} versus {e['b']}?",
                "score": 0.6, "domains": [e["da"], e["db"]], "data": {"a": e["src_id"], "b": e["dst_id"]},
            })
        for c in self.db.query(
                "SELECT c.id, c.text, c.note_id, n.title, n.domain FROM claims c JOIN notes n ON n.id = c.note_id "
                "WHERE c.status = 'disputed' LIMIT ?", (MAX_PER_KIND["contradiction"],)):
            out.append({
                "kind": "contradiction", "dedupe_key": f"disputed:{c['id']}", "title": truncate(c["text"], 160),
                "description": f"A disputed claim in “{c['title']}”.",
                "question": f"What does the current evidence say about this disputed claim: {c['text']}",
                "score": 0.55, "domains": [c["domain"]],
                "data": {"note_id": c["note_id"], "note_title": c["title"], "claim_id": c["id"]},
            })

        out.extend(self._explore_candidates())
        return out

    def _explore_candidates(self) -> list[dict]:
        """Neighbouring disciplines of the ones you work in most, where you have (almost) nothing yet."""
        counts = Counter(r["domain"] for r in self.db.query(
            "SELECT domain FROM notes WHERE domain IS NOT NULL AND type NOT IN ('system', 'conversation')"))
        weights = self.weights()
        if not counts:
            return []
        activity = {d: n * (1.0 + weights.get(f"domain:{d}", 0.0)) for d, n in counts.items()}
        strong = [d for d, _ in sorted(activity.items(), key=lambda kv: -kv[1]) if counts[d] >= 3][:4]
        children: dict[str | None, list[str]] = defaultdict(list)
        for key, dom in DOMAINS.items():
            children[dom.parent].append(key)
        out = []
        for d in strong:
            dom = DOMAINS.get(d)
            if dom is None:
                continue
            related = set(children.get(d, [])) | (set(children.get(dom.parent, [])) if dom.parent else set())
            for other in sorted(related - {d}):
                if counts.get(other, 0) >= 3:
                    continue
                out.append({
                    "kind": "explore", "dedupe_key": f"explore:{other}",
                    "title": f"Explore {domain_label(other)}",
                    "description": f"It borders {domain_label(d)}, where you have {counts[d]} notes, and you have "
                                   f"{counts.get(other, 0)} notes on it so far.",
                    "question": f"What are the central ideas of {domain_label(other)}, and how do they connect to "
                                f"{domain_label(d)}?",
                    "score": 0.25 + 0.05 * math.log1p(counts[d]), "domains": [other, d],
                    "data": {"domain": other, "because_of": d},
                })
        return out[: MAX_PER_KIND["explore"]]

    # ------------------------------------------------------------------------------------------ dashboard
    def refresh(self) -> dict:
        """Recompute suggestions from the current knowledge base. Local analysis only: nothing leaves the computer."""
        with self._refresh_lock:
            return self._refresh()

    def _refresh(self) -> dict:
        weights = self.weights()
        produced, rows, by_kind = set(), [], Counter()
        for item in self._candidates():  # the slow part, done before taking the database write lock
            if by_kind[item["kind"]] >= MAX_PER_KIND[item["kind"]] or item["dedupe_key"] in produced:
                continue
            produced.add(item["dedupe_key"])
            by_kind[item["kind"]] += 1
            keys = self._keys(item["kind"], item["domains"])
            data = {**item["data"], "question": item["question"], "interest_keys": keys,
                    "domains": [d for d in item["domains"] if d]}
            rows.append((item, self._personal_score(item["score"], keys, weights), dumps(data)))
        now, created, stale = iso(), 0, 0
        with self.db.transaction():
            for item, score, data in rows:
                inserted = self.db.execute(
                    "INSERT INTO discoveries(id, kind, title, description, score, status, created, updated, dedupe_key, "
                    "data) VALUES(?,?,?,?,?,'new',?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING",
                    (new_id("dsc"), item["kind"], item["title"], item["description"], score, now, now,
                     item["dedupe_key"], data)).rowcount
                if inserted:
                    created += 1
                else:  # known already: refresh it unless you have acted on it (dismissed ones never come back)
                    self.db.execute("UPDATE discoveries SET title = ?, description = ?, score = ?, status = 'new', "
                                    "updated = ?, data = ? WHERE dedupe_key = ? AND status IN ('new', 'stale')",
                                    (item["title"], item["description"], score, now, data, item["dedupe_key"]))
            # Suggestions whose reason has gone (the notes are now linked, the note was written...) are set aside.
            for row in self.db.query("SELECT id, dedupe_key FROM discoveries WHERE status = 'new'"):
                if row["dedupe_key"] not in produced:
                    self.db.execute("UPDATE discoveries SET status = 'stale', updated = ? WHERE id = ?",
                                    (now, row["id"]))
                    stale += 1
            self.db.set_meta("discovery_refreshed", now)
        if self.app.events:
            self.app.events.publish("discoveries.updated", {"created": created})
        return {"created": created, "set_aside": stale, "open": self.db.scalar(
            "SELECT COUNT(*) FROM discoveries WHERE status = 'new'"), "refreshed": now}

    def _reconcile(self) -> None:
        """Mark research that can no longer finish (failed job, SYNAPSE restarted mid-job) as failed."""
        for row in self.db.query("SELECT id, data, updated FROM discoveries WHERE status = 'researching'"):
            job_id = loads(row["data"], {}).get("job")
            job = self.db.one("SELECT status, error FROM jobs WHERE id = ?", (job_id,)) if job_id else None
            if job is not None and job["status"] in ("queued", "running", "done"):
                continue  # still going, or finished and about to record its result
            if job is None and not job_id:
                try:  # the job is recorded on the suggestion just after it is queued
                    if datetime.now(timezone.utc) - datetime.fromisoformat(row["updated"]) < timedelta(minutes=10):
                        continue
                except (TypeError, ValueError):
                    pass
            reason = (job["error"] if job is not None else None) or "The research job did not finish."
            self._finish(row["id"], "failed", {"error": reason[:500]}, only_if="researching")

    def list(self, *, status: str = "new", kind: str | None = None, limit: int = 50) -> list[dict]:
        self._reconcile()
        sql, params = "SELECT * FROM discoveries WHERE status = ?", [status]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY score DESC, created DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        return [self._view(r) for r in self.db.query(sql, params)]

    def get(self, discovery_id: str) -> dict:
        row = self.db.one("SELECT * FROM discoveries WHERE id = ?", (discovery_id,))
        if row is None:
            raise KeyError(discovery_id)
        return self._view(row)

    @staticmethod
    def _view(row) -> dict:
        data = loads(row["data"], {})
        return {"id": row["id"], "kind": row["kind"], "kind_label": KINDS.get(row["kind"], row["kind"]),
                "title": row["title"], "description": row["description"], "score": row["score"],
                "status": row["status"], "feedback": loads(row["feedback"], None), "created": row["created"],
                "updated": row["updated"], "question": data.get("question"), "data": data}

    def counts(self) -> dict:
        self._reconcile()
        return {r["status"]: r["n"] for r in self.db.query("SELECT status, COUNT(*) AS n FROM discoveries GROUP BY status")}

    # ------------------------------------------------------------------------------------------ decisions
    def approve(self, discovery_id: str, *, research: bool = True, mode: str = "standard", actor: str = "user",
                question: str | None = None) -> dict:
        """Approve a suggestion. With ``research`` this authorises a research job for its question."""
        item = self.get(discovery_id)
        text = (question or item["question"] or item["title"]).strip()[:2000]
        # Claim the suggestion atomically, so two clicks (or two devices) cannot start two research jobs.
        claimed = self.db.execute(
            f"UPDATE discoveries SET status = ?, updated = ? WHERE id = ? AND status IN ({','.join('?' * len(OPEN))})",
            ("researching" if research else "approved", iso(), discovery_id, *OPEN)).rowcount
        if not claimed:
            raise ValueError(f"This suggestion is already {self.get(discovery_id)['status']}.")
        self._adjust(item["data"].get("interest_keys", []), +0.2)
        if not research:
            self.app.sentinel.audit(actor, "discovery-approved", discovery_id, "no research")
            return self.get(discovery_id)
        self.app.sentinel.audit(actor, "discovery-research-approved", discovery_id, truncate(text, 200))

        def work(progress):
            progress(0.1, "Researching an approved discovery")
            try:
                result = self.app.assistant.ask(text, agent="explorer", mode=mode, research=True)
            except Exception as exc:  # noqa: BLE001 - recorded on the suggestion, then re-raised for the job record
                self._finish(discovery_id, "failed", {"error": f"{type(exc).__name__}: {exc}"[:500]})
                raise
            conversation = (result.get("conversation") or {}).get("id")
            self._finish(discovery_id, "researched", {"conversation_id": conversation,
                                                       "research": result.get("research", {}).get("performed")})
            return {"conversation_id": conversation}

        job = self.app.jobs.submit("discovery-research", work, params={"discovery": discovery_id},
                                   message="Researching: " + truncate(text, 120))
        self._merge_data(discovery_id, {"job": job})
        return self.get(discovery_id)

    def _merge_data(self, discovery_id: str, values: dict) -> None:
        with self.db.transaction():  # read-modify-write: the job thread may be recording its result at the same time
            row = self.db.one("SELECT data FROM discoveries WHERE id = ?", (discovery_id,))
            if row is not None:
                self.db.execute("UPDATE discoveries SET data = ? WHERE id = ?",
                                (dumps({**loads(row["data"], {}), **values}), discovery_id))

    def _finish(self, discovery_id: str, status: str, values: dict, only_if: str | None = None) -> None:
        with self.db.transaction():
            row = self.db.one("SELECT status FROM discoveries WHERE id = ?", (discovery_id,))
            if row is None or (only_if and row["status"] != only_if):
                return
            self._merge_data(discovery_id, values)
            self.db.execute("UPDATE discoveries SET status = ?, updated = ? WHERE id = ?", (status, iso(), discovery_id))
        if self.app.events:
            self.app.events.publish("discoveries.updated", {"id": discovery_id, "status": status})

    def dismiss(self, discovery_id: str, *, reason: str | None = None, actor: str = "user") -> dict:
        item = self.get(discovery_id)
        self._adjust(item["data"].get("interest_keys", []), -0.15)
        feedback = {"dismissed": iso(), "reason": (reason or "").strip()[:500] or None}
        self.db.execute("UPDATE discoveries SET status = 'dismissed', feedback = ?, updated = ? WHERE id = ?",
                        (dumps(feedback), iso(), discovery_id))
        self.app.sentinel.audit(actor, "discovery-dismissed", discovery_id, feedback["reason"] or "")
        return self.get(discovery_id)

    def feedback(self, discovery_id: str, *, useful: bool, comment: str | None = None) -> dict:
        item = self.get(discovery_id)
        self._adjust(item["data"].get("interest_keys", []), 0.1 if useful else -0.1)
        feedback = {**(item["feedback"] or {}), "useful": useful, "comment": (comment or "").strip()[:500] or None,
                    "at": iso()}
        self.db.execute("UPDATE discoveries SET feedback = ?, updated = ? WHERE id = ?",
                        (dumps(feedback), iso(), discovery_id))
        return self.get(discovery_id)
