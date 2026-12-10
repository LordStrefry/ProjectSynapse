"""Knowledge gaps: three different things, kept apart.

* ``vault-gap``: something SYNAPSE does not know yet (a concept that came up with no note behind it).
* ``literature-gap``: something the literature SYNAPSE read does not adequately explain (a search found little,
  or only weak or conflicting evidence).
* ``open-question``: something the literature itself says is not known ("remains unclear", "further research is
  needed"), recorded with the source and the sentence that says so.

A gap is recorded once (by kind and topic); seeing it again raises its relevance instead of adding a copy.
Turning a gap into research is the research queue's job, within the limits and approval rules set there.
"""

from __future__ import annotations

import re
from typing import Any

from ..util import dumps, iso, loads, new_id, normalize_name, split_sentences, truncate

GAP_KINDS = {
    "vault-gap": "SYNAPSE has no knowledge of this yet",
    "literature-gap": "The literature SYNAPSE read does not adequately explain this",
    "open-question": "The literature says this is not yet known",
}
GAP_STATUSES = ("open", "queued", "investigating", "resolved", "dismissed")
# A subject without a note that comes up in this many questions is flagged as missing foundational knowledge.
FOUNDATION_MENTIONS = 3
SHORT_LABELS = {"vault-gap": "no note on it yet", "literature-gap": "the sources read do not cover it well",
                "open-question": "a source says it is not yet known"}
# Words that make a phrase about the conversation or about teaching, not about a subject.
META_WORDS = {"earlier", "previous", "different", "several", "various", "other", "session", "sessions", "course",
              "courses", "major", "majors", "student", "students", "undergraduate", "graduate", "curriculum",
              "learning", "outcomes", "level", "levels", "concept", "concepts", "terminology", "question",
              "questions", "answer", "note", "notes", "study", "studies", "paper", "papers", "article", "articles",
              "review", "reviews", "result", "results", "finding", "findings", "source", "sources", "research",
              "author", "authors", "user", "synapse", "example", "examples", "important", "key", "main"}
UNKNOWN = re.compile(
    r"\b(remains?|is|are|was|were|still) (still |largely |currently |as yet )?(unclear|unknown|uncertain|unresolved|"
    r"controversial|debated)\b"
    r"|\b(remains?|is|are|was|were) (still |largely )?(poorly |incompletely |not (yet |fully |well |completely )?)"
    r"(understood|established|determined|elucidated|explained|characteri[sz]ed|known)\b"
    r"|\bfurther (research|studies|work|investigation|trials) (is|are) (needed|required|warranted)\b"
    r"|\b(little|limited) is known\b|\bknowledge gaps?\b|\bhas not (yet )?been (established|determined|studied|"
    r"investigated|elucidated)\b|\b(an )?open question\b", re.I)


def _flat(text: str) -> str:
    """Lower case, punctuation and hyphens as spaces: "Fc-gamma receptor's" and "Fc gamma receptor s" match."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def unknown_statements(text: str, limit: int = 3) -> list[str]:
    """Sentences in which a source says something is not known."""
    out = []
    for sentence in split_sentences(re.sub(r"\s+", " ", text or "")):
        if UNKNOWN.search(sentence) and 40 <= len(sentence) <= 600:
            out.append(sentence.strip())
            if len(out) >= limit:
                break
    return out


class GapService:
    def __init__(self, app):
        self.app = app
        self.db = app.db

    @staticmethod
    def key(kind: str, topic: str) -> str:
        return f"{kind}:{normalize_name(topic)[:300]}"

    def record(self, kind: str, topic: str, *, detail: str = "", domain: str | None = None, relevance: float = 0.5,
               origin_note: str | None = None, origin_task: str | None = None,
               evidence: dict | None = None) -> tuple[dict, bool]:
        if kind not in GAP_KINDS:
            raise ValueError(f"Unknown kind of gap {kind!r}")
        topic = truncate(re.sub(r"\s+", " ", topic).strip(), 300)
        key = self.key(kind, topic)
        now = iso()
        row = self.db.one("SELECT * FROM knowledge_gaps WHERE key = ?", (key,))
        if row is not None:
            items = loads(row["evidence"], []) or []
            if evidence and evidence not in items:
                items = (items + [evidence])[-5:]
            mentions = row["mentions"] + 1
            new_relevance = min(1.0, max(row["relevance"], relevance) + 0.05)
            self.db.execute("UPDATE knowledge_gaps SET mentions = ?, relevance = ?, evidence = ?, updated = ? "
                            "WHERE id = ?", (mentions, new_relevance, dumps(items), now, row["id"]))
            if kind == "vault-gap" and mentions >= FOUNDATION_MENTIONS and row["status"] == "open":
                self._flag_foundation(row["id"], topic, mentions)
            return self.get(row["id"]), False
        gap_id = new_id("gap", 10)
        self.db.execute(
            "INSERT INTO knowledge_gaps(id, kind, topic, key, detail, domain, relevance, mentions, status, origin_note, "
            "origin_task, evidence, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (gap_id, kind, topic, key, detail[:1000], domain, round(max(0.0, min(1.0, relevance)), 3), 1, "open",
             origin_note, origin_task, dumps([evidence] if evidence else []), now, now))
        events = getattr(self.app, "events", None)
        if events is not None:
            events.publish("gap.added", {"id": gap_id, "kind": kind, "topic": topic})
        return self.get(gap_id), True

    def _flag_foundation(self, gap_id: str, topic: str, mentions: int) -> None:
        """A subject that keeps coming up without a note is missing foundational knowledge: worth a review item."""
        self.app.review.add("missing-foundation", f"Missing foundation: {truncate(topic, 120)}",
                            f"This came up in {mentions} questions and SYNAPSE has no note on it yet. Researching it "
                            "would give later answers a foundation.",
                            dedupe_key=f"foundation:{gap_id}", data={"gap_id": gap_id, "topic": topic},
                            origin="gaps")

    def find(self, kind: str, topic: str) -> dict | None:
        row = self.db.one("SELECT id FROM knowledge_gaps WHERE key = ?",
                          (self.key(kind, truncate(re.sub(r"\s+", " ", topic).strip(), 300)),))
        return self.get(row["id"]) if row else None

    def get(self, gap_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM knowledge_gaps WHERE id = ?", (gap_id,))
        if row is None:
            return None
        gap = dict(row)
        gap["evidence"] = loads(row["evidence"], []) or []
        gap["kind_label"] = GAP_KINDS.get(row["kind"], row["kind"])
        return gap

    def list(self, *, kind: str | None = None, status: str | None = "open", limit: int = 200,
             domain: str | None = None, tasks: list[str] | None = None) -> list[dict]:
        sql, params = "SELECT id FROM knowledge_gaps WHERE 1=1", []
        if tasks:
            sql += f" AND origin_task IN ({','.join('?' * len(tasks))})"
            params += list(tasks)
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if status:
            sql += " AND status = ?"
            params.append(status)
        if domain:
            sql += " AND domain = ?"
            params.append(domain)
        sql += " ORDER BY relevance DESC, mentions DESC, updated DESC LIMIT ?"
        params.append(max(1, min(limit, 2000)))
        return [self.get(r["id"]) for r in self.db.query(sql, params)]

    def counts(self) -> dict[str, Any]:
        rows = self.db.query("SELECT kind, status, COUNT(*) AS n FROM knowledge_gaps GROUP BY kind, status")
        out: dict[str, Any] = {k: {} for k in GAP_KINDS}
        for r in rows:
            out.setdefault(r["kind"], {})[r["status"]] = r["n"]
        return out

    def set_status(self, gap_id: str, status: str, *, task_id: str | None = None) -> dict:
        if status not in GAP_STATUSES:
            raise ValueError(f"Unknown gap status {status!r}")
        if self.get(gap_id) is None:
            raise LookupError(gap_id)
        fields = {"status": status, "updated": iso()}
        if task_id:
            fields["task_id"] = task_id
        self.db.execute(f"UPDATE knowledge_gaps SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                        (*fields.values(), gap_id))
        return self.get(gap_id)

    # ------------------------------------------------------------------ finding gaps in a research result
    @staticmethod
    def plausible_topic(topic: str, source_text: str = "") -> bool:
        """A phrase worth recording as a gap: a subject (not words about the conversation or about teaching) that
        the retrieved sources themselves use."""
        words = [w.lower() for w in re.findall(r"[\w\-']+", topic)]
        if not 1 <= len(words) <= 6 or len(topic) < 4:
            return False
        if any(w in META_WORDS for w in words):
            return False
        if source_text and f" {_flat(topic)} " not in source_text:
            return False
        return True

    def _source_text(self, answer: dict) -> str:
        """The titles and abstracts of the answer's sources, normalized for phrase look-ups."""
        parts = []
        for s in (answer.get("knowledge") or {}).get("sources") or []:
            if not s.get("id"):
                continue
            row = self.db.one("SELECT s.abstract, n.title FROM sources s JOIN notes n ON n.id = s.note_id "
                              "WHERE s.note_id = ?", (s["id"],))
            if row is not None:
                parts.append(f"{row['title']} {row['abstract'] or ''}")
        return f" {_flat(' '.join(parts))} " if parts else ""

    def from_answer(self, answer: dict, *, question: str, task_id: str | None = None,
                    domain: str | None = None) -> dict:
        """Gaps found while answering one question. Returns {"vault": [...], "literature": [...], "open": [...]}."""
        found: dict[str, list[dict]] = {"vault": [], "literature": [], "open": []}
        note_id = ((answer.get("knowledge") or {}).get("conversation_note") or {}).get("id")
        source_text = self._source_text(answer)
        for item in answer.get("follow_ups") or []:
            if item.get("kind") != "gap":
                continue
            topic = re.sub(r"^explore:\s*", "", str(item.get("title") or ""), flags=re.I).strip()
            if not self.plausible_topic(topic, source_text):
                continue
            # Model-free gaps are keyphrases of the answer: a weak signal until they come up again.
            gap, created = self.record("vault-gap", topic, detail=f"Came up while researching: {truncate(question, 200)}",
                                       domain=domain, relevance=0.3, origin_note=note_id, origin_task=task_id)
            found["vault"].append({**gap, "new": created})
        research = answer.get("research") or {}
        cited = (answer.get("citations") or {}).get("sources") or []
        if research.get("performed") and len(cited) < 2:
            gap, created = self.record(
                "literature-gap", question,
                detail=(f"The research found {len(answer.get('sources') or [])} source(s) and the answer cited "
                        f"{len(cited)}; the literature SYNAPSE could reach does not adequately cover this."),
                domain=domain, relevance=0.45, origin_note=note_id, origin_task=task_id,
                evidence={"searched": research.get("sources_used") or [], "date": iso()[:10]})
            found["literature"].append({**gap, "new": created})
        source_ids = [s.get("id") for s in (answer.get("knowledge") or {}).get("sources") or [] if s.get("id")]
        for sid in source_ids[:12]:
            src = self.db.one("SELECT s.abstract, n.title, n.path FROM sources s JOIN notes n ON n.id = s.note_id "
                              "WHERE s.note_id = ?", (sid,))
            if src is None or not src["abstract"]:
                continue
            for sentence in unknown_statements(src["abstract"]):
                gap, created = self.record(
                    "open-question", sentence, detail="Stated as unknown by a source", domain=domain,
                    relevance=0.55, origin_note=note_id, origin_task=task_id,
                    evidence={"source_id": sid, "source": src["title"], "quote": sentence})
                found["open"].append({**gap, "new": created})
        return found
