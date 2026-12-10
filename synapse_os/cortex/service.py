"""Verification of the claims stored in the vault.

``ClaimService.verify_note`` checks every claim of a note against the sources its footnotes cite:

1. Each footnote is resolved to a source note (by note id, by the wikilink in the footnote, or by a DOI/PMID in it).
2. The source's accessible text is read: its stored abstract, an ingested document's text, or (only when asked,
   through the polite research client) an open-access full text from Europe PMC or an abstract from PubMed.
3. ``ClaimVerifier`` decides a verdict per source and copies the supporting passage.
4. The note is updated through ``NoteService.patch`` (conflict-safe): SYNAPSE's evidence lines under the claim are
   replaced, lines you wrote are kept, and the claim's status and certainty change only within the rules below.
5. Contradictions, citations that do not discuss the claim, and retracted sources go to the review center.

Status rules. SYNAPSE changes a claim's status only when the status is one it sets itself (``ai-generated``,
``unverified``, ``source-supported``, ``source-excerpt``). Your statuses (``user-verified``, ``user-asserted``,
``computed``, ``outdated``) are never changed: a problem is flagged for review instead. ``disputed`` is never cleared
automatically: a disagreement stays recorded until you resolve it.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..research.http import NetworkUnavailable, SourceHTTPError
from ..research.models import SourceRecord, clean_doi
from ..sentinel import injection_score
from ..util import iso, loads, truncate
from ..vault.markdown import NoteDocument, format_evidence_line, parse_note, wikilink
from .certainty import CONSENSUS_CATEGORIES, LAYERS, assess_certainty, consensus_category, knowledge_layer
from .claims import ClaimVerifier, EvidenceRecord, EvidenceText, aggregate_verdict

log = logging.getLogger(__name__)

AUTO_STATUSES = {None, "", "ai-generated", "unverified", "source-supported", "source-excerpt"}
USER_STATUSES = {"user-verified", "user-asserted", "computed", "outdated"}
EVIDENCE_NOTE_TYPES = {"source", "document"}
_WIKILINK = re.compile(r"\[\[([^\[\]|#\n]+)")
_PMID = re.compile(r"\bPMID:?\s*(\d{4,9})\b", re.I)


def next_status(current: str | None, aggregate: dict, *, by: str | None = None) -> str | None:
    """The status a claim should have after verification, or None to leave it unchanged."""
    target = aggregate.get("status")
    verdict = aggregate.get("verdict")
    if current in USER_STATUSES:
        if target == "user-verified" and current == "user-asserted":
            return "user-verified"  # you attached a source that supports your own statement
        return None
    if current == "disputed":
        return "retracted-source" if target == "retracted-source" else None
    if target:
        return target if target != current else None
    if current == "source-supported" and verdict not in ("verified", "verified-with-doubt"):
        # The support SYNAPSE found earlier is no longer there (for example, the citation was removed).
        return "ai-generated" if (by or "").startswith("ai/") else "unverified"
    return None


def evidence_lines(records: list[EvidenceRecord]) -> list[str]:
    """Evidence lines for the records SYNAPSE made (records you wrote are already in the note)."""
    lines = []
    for r in records:
        if r.by == "user":
            continue
        if r.line:  # kept as it was (for example, a full-text check that cannot be repeated offline)
            lines.append(r.line)
            continue
        quote = r.quote
        if quote and injection_score(quote)[0] >= 0.5:
            quote = None
            r.reasons.append("quote withheld: the passage contains instructions aimed at an AI")
        location = r.location if r.basis != "title" else "title only"
        attrs: dict[str, Any] = {"checked": r.checked or iso()[:10], "method": r.method,
                                 "score": r.score if r.verdict not in ("unverifiable",) else None,
                                 "review": "needed" if r.needs_review else None,
                                 "note": "; ".join(r.reasons)[:300] if r.reasons else None}
        lines.append(format_evidence_line(r.verdict, r.link or f"[[{r.source_id}]]", location=location, quote=quote,
                                          attrs=attrs))
    return lines


def full_text_segments(text: str | None) -> list[tuple[str, str]]:
    """Split the pipeline's open-access full text ("## Section\ntext ...") into labelled passages."""
    out: list[tuple[str, str]] = []
    for block in re.split(r"(?m)^## ", text or ""):
        if not block.strip():
            continue
        name, _sep, body = block.partition("\n")
        if body.strip():
            out.append((f"full text: {name.strip() or 'section'}", body.strip()))
    return out


def evidence_from_entry(entry: dict) -> EvidenceText:
    """The text the answer pipeline retrieved for one source (its abstract, plus open-access sections if fetched)."""
    record = entry.get("record")
    authors = list(getattr(record, "authors", None) or [])
    title = entry.get("note_title") or entry.get("title") or ""
    link = wikilink(entry["note_path"], entry.get("note_title")) if entry.get("note_path") else (
        f"[[{entry['note_title']}]]" if entry.get("note_title") else None)
    kw = {"design": entry.get("design"), "year": entry.get("year"), "retracted": bool(entry.get("retracted")),
          "peer_reviewed": entry.get("peer_reviewed"),
          "first_author": SourceRecord.surname(authors[0]) if authors else None, "link": link}
    source_id = entry.get("note_id") or entry.get("doi") or entry.get("pmid") or title
    abstract = EvidenceText.from_abstract(source_id, entry.get("title") or title, entry.get("abstract"), **kw)
    full = full_text_segments(entry.get("full_text"))
    if full:
        return EvidenceText(source_id, abstract.title, abstract.segments + full, basis="full-text", **kw)
    return abstract


class ClaimService:
    def __init__(self, app):
        self.app = app

    @property
    def verifier(self) -> ClaimVerifier:
        return ClaimVerifier(self.app.ai)

    # ------------------------------------------------------------------ reading sources
    def source_evidence(self, source_note_id: str, *, fetch: bool = False) -> EvidenceText | None:
        """The accessible text of a source note, or None when the note is not a source or document."""
        db = self.app.db
        note = db.one("SELECT id, title, path, type, privacy FROM notes WHERE id = ?", (source_note_id,))
        if note is None or note["type"] not in EVIDENCE_NOTE_TYPES:
            return None
        src = db.one("SELECT * FROM sources WHERE note_id = ?", (source_note_id,))
        authors = loads(src["authors"], []) if src else []
        kw = {"design": (src["study_design"] or src["evidence_level"]) if src else None,
              "year": src["year"] if src else None, "retracted": bool(src["retracted"]) if src else False,
              "peer_reviewed": (None if src is None or src["peer_reviewed"] is None else bool(src["peer_reviewed"])),
              "first_author": SourceRecord.surname(authors[0]) if authors else None,
              "link": wikilink(note["path"], note["title"])}
        title = (src["title"] if src and src["title"] else note["title"]) or ""
        if fetch and src is not None:
            full = self._fetch_full_text(src)
            if full:
                return EvidenceText(source_note_id, title, full, basis="full-text", **kw)
        if note["type"] == "document":
            segments = [(f"document: {r['heading']}" if r["heading"] else "document", r["text"])
                        for r in db.query("SELECT heading, text FROM chunks WHERE note_id = ? ORDER BY ord",
                                          (source_note_id,))]
            segments = [(loc, re.sub(r"^#+ .*\n", "", text)) for loc, text in segments if text.strip()]
            if segments:
                return EvidenceText(source_note_id, title, segments, basis="document", **kw)
        abstract = src["abstract"] if src else None
        if not abstract and fetch and src is not None:
            abstract = self._fetch_abstract(src)
        return EvidenceText.from_abstract(source_note_id, title, abstract, **kw)

    def _fetch_full_text(self, src) -> list[tuple[str, str]] | None:
        """Open-access full text (Europe PMC), only when enabled. Network use is logged by the research client."""
        if not (src["pmcid"] and self.app.config.research.full_text_open_access):
            return None
        conn = self.app.research.connectors.get("europepmc")
        if conn is None:
            return None
        try:
            sections = conn.full_text(src["pmcid"]) or {}
        except (NetworkUnavailable, SourceHTTPError):
            return None
        except Exception:  # noqa: BLE001 - a malformed response must not break verification
            log.exception("full text fetch failed")
            return None
        return [(f"full text: {name}", text) for name, text in sections.items() if text and text.strip()] or None

    def _fetch_abstract(self, src) -> str | None:
        try:
            if src["pmid"] and "pubmed" in self.app.research.connectors:
                recs = self.app.research.connectors["pubmed"].fetch([src["pmid"]])
                if recs and recs[0].abstract:
                    return recs[0].abstract
            if src["doi"] and "europepmc" in self.app.research.connectors:
                recs = self.app.research.connectors["europepmc"].search(f'DOI:"{src["doi"]}"', 1)
                if recs and recs[0].abstract:
                    return recs[0].abstract
        except (NetworkUnavailable, SourceHTTPError):
            return None
        except Exception:  # noqa: BLE001
            log.exception("abstract fetch failed")
        return None

    def claim_sources(self, footnotes: dict[str, str], refs: list[str]) -> list[str]:
        """Source note ids for a claim's footnote labels (by id, by the footnote's wikilink, or by DOI/PMID)."""
        db = self.app.db
        out: list[str] = []
        for label in refs:
            if db.one("SELECT 1 FROM notes WHERE id = ?", (label,)):
                out.append(label)
                continue
            text = footnotes.get(label, "")
            m = _WIKILINK.search(text)
            if m:
                from ..util import normalize_name

                name = normalize_name(m.group(1).split("/")[-1])
                hit = db.one("SELECT note_id FROM note_names WHERE name = ? LIMIT 1", (name,))
                if hit:
                    out.append(hit["note_id"])
                    continue
            doi = clean_doi(text)
            if doi:
                hit = db.one("SELECT note_id FROM sources WHERE lower(doi) = ?", (doi,))
                if hit:
                    out.append(hit["note_id"])
                    continue
            pm = _PMID.search(text)
            if pm:
                hit = db.one("SELECT note_id FROM sources WHERE pmid = ?", (pm.group(1),))
                if hit:
                    out.append(hit["note_id"])
        return list(dict.fromkeys(out))

    # ------------------------------------------------------------------ verification
    def check_new_claim(self, text: str, entries: list[dict], *, privacy: str, use_model: bool) -> dict:
        """Verify a claim the answer pipeline is about to save, against the sources it cites."""
        allow_external = privacy in self.app.config.privacy.external_ai_allowed
        records = []
        texts = {}
        for entry in entries:
            ev_text = evidence_from_entry(entry)
            texts[ev_text.source_id] = " ".join(t for _l, t in ev_text.segments)
            records.append(self.verifier.verify(text, ev_text, privacy=privacy, allow_external=allow_external,
                                                use_model=use_model))
        aggregate = aggregate_verdict(records)
        cert = assess_certainty(records, claim=text, texts=texts) if records else None
        return {"records": records, "aggregate": aggregate, "certainty": cert}

    def verify_note(self, ref: str, *, block_ids: list[str] | None = None, use_model: bool = True,
                    fetch: bool = False, actor: str = "synapse") -> dict:
        notes = self.app.notes
        row = notes.get_row(ref)
        text, _hash = self.app.fs.read_with_hash(row["path"])
        parsed = parse_note(text, row["path"])
        privacy = row["privacy"] or "personal"
        allow_external = privacy in self.app.config.privacy.external_ai_allowed
        plans: list[dict] = []
        for claim in parsed.claims:
            if block_ids and claim.block_id not in block_ids:
                continue
            sources = self.claim_sources(parsed.footnotes, claim.source_refs)
            previous = [self._record_from_line(ev) for ev in claim.evidence]
            records: list[EvidenceRecord] = [r for r in previous if r is not None and r.by == "user"]
            earlier_full_text = {r.source_id: r for r in previous
                                 if r is not None and r.by != "user" and r.basis == "full-text"}
            texts: dict[str, str] = {}
            for sid in sources:
                if any(r.source_id == sid for r in records):
                    continue  # you already recorded a verdict for this source
                ev_text = self.source_evidence(sid, fetch=fetch)
                if ev_text is None:
                    continue
                if sid in earlier_full_text and ev_text.basis != "full-text":
                    records.append(earlier_full_text[sid])  # an abstract cannot overrule an earlier full-text check
                    continue
                texts[sid] = " ".join(t for _l, t in ev_text.segments)
                records.append(self.verifier.verify(claim.text, ev_text, privacy=privacy, allow_external=allow_external,
                                                    use_model=use_model))
            if not records:
                plans.append({"claim": claim, "records": [], "aggregate": aggregate_verdict([]), "certainty": None,
                              "sources": sources})
                continue
            agg = aggregate_verdict(records)
            cert = assess_certainty(records, claim=claim.text, texts=texts)
            plans.append({"claim": claim, "records": records, "aggregate": agg, "certainty": cert, "sources": sources})

        report: list[dict] = []

        def mutate(doc: NoteDocument) -> bool:
            report.clear()
            changed = False
            for plan in plans:
                claim = plan["claim"]
                block_id = claim.block_id
                if not plan["records"]:
                    report.append(self._claim_report(row, claim, plan, None))
                    continue
                if not block_id:
                    block_id = self._ensure_block_id(doc, claim.text)
                    if not block_id:
                        continue
                changed |= doc.set_claim_evidence(block_id, evidence_lines(plan["records"]))
                current = claim.attrs.get("status")
                new = next_status(current, plan["aggregate"], by=claim.attrs.get("by"))
                level = plan["certainty"]["level"] if plan["certainty"] else None
                updates: dict[str, Any] = {"certainty": level if level and level != "not-rated" else None}
                if new:
                    updates["status"] = new
                changed |= doc.update_claim(block_id, **updates)
                report.append(self._claim_report(row, claim, plan, new, block_id=block_id))
            if changed:
                checked = sum(1 for p in plans if p["records"])
                doc.add_history(f"Checked {checked} claim(s) against their sources ("
                                + ("model-assisted" if any(r.method.startswith("model:") for p in plans
                                                           for r in p["records"]) else "text match") + ")")
            return changed

        result = notes.patch(row["id"], mutate, actor=actor) if any(p["records"] for p in plans) else None
        if result is None:  # nothing to check: report the claims as they are
            report = [self._claim_report(row, p["claim"], p, None) for p in plans]
        self._flag(row, report)
        return {"note": {"id": row["id"], "title": row["title"], "path": row["path"]},
                "changed": bool(result and result.changed), "claims": report,
                "checked": sum(1 for r in report if r["records"]),
                "without_sources": sum(1 for r in report if not r["records"])}

    @staticmethod
    def _ensure_block_id(doc: NoteDocument, text: str) -> str | None:
        return doc.ensure_claim_block_id(text)

    def target_id(self, name: str | None) -> str | None:
        """The note an evidence line's link points at (by title, file name or alias)."""
        if not name:
            return None
        from ..util import normalize_name

        hit = self.app.db.one("SELECT note_id FROM note_names WHERE name = ? ORDER BY CASE kind WHEN 'title' THEN 0 "
                              "WHEN 'file' THEN 1 ELSE 2 END LIMIT 1", (normalize_name(name),))
        return hit["note_id"] if hit else None

    def _record_from_line(self, ev) -> EvidenceRecord | None:
        """An evidence line already in the note, as a record (yours, or SYNAPSE's earlier check)."""
        if ev.verdict not in ("supports", "partial", "contradicts", "not-addressed", "unverifiable"):
            return None
        sid = self.target_id(ev.target) or ev.target or ""
        meta = self.app.db.one("SELECT study_design, evidence_level, year, retracted, peer_reviewed FROM sources "
                               "WHERE note_id = ?", (sid,)) if sid else None
        try:
            score = float(ev.attrs.get("score") or 0.0)
        except ValueError:
            score = 0.0
        reasons = [x.strip() for x in (ev.attrs.get("note") or "").split(";") if x.strip()]
        return EvidenceRecord(
            source_id=sid, verdict=ev.verdict, basis=ev.basis, location=ev.location, quote=ev.quote, score=score,
            method=ev.attrs.get("method") or "user", reasons=reasons, needs_review=bool(ev.attrs.get("review")),
            checked=ev.attrs.get("checked") or "", by=ev.by, link=f"[[{ev.target}]]" if ev.target else None,
            design=(meta["study_design"] or meta["evidence_level"]) if meta else None,
            year=meta["year"] if meta else None, retracted=bool(meta["retracted"]) if meta else False,
            peer_reviewed=None if meta is None or meta["peer_reviewed"] is None else bool(meta["peer_reviewed"]),
            line=None if ev.by == "user" else _line_text(ev))

    def _claim_report(self, row, claim, plan: dict, new_status: str | None, *, block_id: str | None = None) -> dict:
        records = plan["records"]
        agg = plan["aggregate"]
        status = new_status or claim.attrs.get("status") or "user-asserted"
        category, reason = consensus_category(status=status, records=records, certainty=plan["certainty"],
                                              epistemic=claim.attrs.get("epistemic"), note_type=row["type"],
                                              this_year=int(iso()[:4]))
        return {"claim_id": f"{row['id']}#{block_id or claim.block_id}" if (block_id or claim.block_id) else None,
                "block_id": block_id or claim.block_id, "text": claim.text, "status_before": claim.attrs.get("status"),
                "status": status, "status_changed": bool(new_status), "verdict": agg["verdict"],
                "summary": agg["summary"], "certainty": plan["certainty"], "consensus": category,
                "consensus_label": CONSENSUS_CATEGORIES[category], "consensus_reason": reason,
                "layer": knowledge_layer(status), "records": [r.as_dict() for r in records],
                "sources": plan.get("sources", [])}

    def _flag(self, row, report: list[dict]) -> None:
        for item in report:
            if item["records"] and item["block_id"]:
                self.flag_claim(row, item["block_id"], item["text"], item["verdict"], item["records"],
                                status=item["status"])

    def flag_claim(self, row, block_id: str, text: str, verdict: str, records: list[dict], *,
                   status: str | None = None) -> str | None:
        """Put a claim whose check found a problem into the review center. Returns the review item id, if new."""
        key = f"{row['id']}#{block_id}"
        data = {"note_id": row["id"], "note_title": row["title"], "block_id": block_id, "claim": text,
                "verdict": verdict, "status": status,
                "records": [{k: r.get(k) for k in ("source_id", "verdict", "quote", "location", "reasons", "link",
                                                     "basis")} for r in records][:6]}
        review = self.app.review
        title = truncate(text, 120)
        if verdict in ("disputed", "contradicted", "possible-contradiction", "verified-with-doubt"):
            detail = "A source SYNAPSE read reports the opposite of this claim"
            if verdict == "possible-contradiction":
                detail += " (found by text matching only: check the quoted passage)"
            elif verdict == "verified-with-doubt":
                detail += ", while another source supports it"
            return review.add("contradiction", title, detail + ".", dedupe_key=f"contradiction:{key}", data=data,
                              severity="important", category="integrity", origin="verification")
        if verdict == "not-supported":
            return review.add("unsupported-claim", title, "The cited source(s) do not discuss this claim.",
                              dedupe_key=f"unsupported:{key}", data=data, category="integrity", origin="verification")
        if verdict == "retracted":
            return review.add("retracted-source", title, "This claim relies on a retracted source.",
                              dedupe_key=f"retracted-claim:{key}", data=data, severity="important",
                              category="integrity", origin="verification")
        if verdict == "partial" and any("does not report" in "; ".join(r.get("reasons") or []) for r in records):
            return review.add("weak-support", title, "A number in this claim does not appear in its source.",
                              dedupe_key=f"numbers:{key}", data=data, category="integrity", origin="verification")
        return None

    # ------------------------------------------------------------------ reading assessments
    def records_for_claim(self, claim_id: str) -> list[EvidenceRecord]:
        db = self.app.db
        out = []
        for r in db.query("""SELECT e.*, s.study_design, s.evidence_level, s.year, s.retracted, s.peer_reviewed,
                                    s.authors, n.title AS dst_title, n.path AS dst_path
                             FROM claim_evidence e LEFT JOIN sources s ON s.note_id = e.dst_id
                             LEFT JOIN notes n ON n.id = e.dst_id WHERE e.claim_id = ? ORDER BY e.line""", (claim_id,)):
            authors = loads(r["authors"], []) if r["authors"] else []
            reasons = [x.strip() for x in (r["note"] or "").split(";") if x.strip()]
            out.append(EvidenceRecord(
                source_id=r["dst_id"] or r["dst_name"] or "", verdict=r["verdict"], basis=r["basis"] or "abstract",
                location=r["location"], quote=r["quote"], score=r["score"] or 0.0, method=r["method"] or "user",
                reasons=reasons, needs_review=bool(r["review"]), checked=r["checked"] or "",
                design=r["study_design"] or r["evidence_level"], year=r["year"],
                retracted=bool(r["retracted"]) if r["retracted"] is not None else False,
                peer_reviewed=None if r["peer_reviewed"] is None else bool(r["peer_reviewed"]),
                first_author=SourceRecord.surname(authors[0]) if authors else None,
                link=wikilink(r["dst_path"], r["dst_title"]) if r["dst_path"] else (f"[[{r['dst_name']}]]"
                                                                                    if r["dst_name"] else None),
                by=r["by"] or "synapse"))
        return out

    def assess(self, claim_id: str) -> dict:
        db = self.app.db
        claim = db.one("""SELECT c.*, n.title AS note_title, n.type AS note_type, n.path AS note_path
                          FROM claims c JOIN notes n ON n.id = c.note_id WHERE c.id = ?""", (claim_id,))
        if claim is None:
            raise LookupError(claim_id)
        records = self.records_for_claim(claim_id)
        texts = {}
        for r in records:
            src = db.one("SELECT abstract FROM sources WHERE note_id = ?", (r.source_id,))
            if src and src["abstract"]:
                texts[r.source_id] = src["abstract"]
        attrs = loads(claim["attrs"], {})
        cert = assess_certainty(records, claim=claim["text"], texts=texts) if records else None
        category, reason = consensus_category(status=claim["status"], records=records, certainty=cert,
                                              epistemic=attrs.get("epistemic"), note_type=claim["note_type"],
                                              foundational=str(attrs.get("foundational", "")).lower() in ("true", "yes"),
                                              this_year=int(iso()[:4]))
        agg = aggregate_verdict(records)
        layer = knowledge_layer(claim["status"])
        return {"id": claim_id, "text": claim["text"], "status": claim["status"], "by": claim["by"],
                "note": {"id": claim["note_id"], "title": claim["note_title"], "path": claim["note_path"]},
                "layer": layer, "layer_label": LAYERS[layer], "verdict": agg["verdict"], "summary": agg["summary"],
                "certainty": cert, "consensus": category, "consensus_label": CONSENSUS_CATEGORIES[category],
                "consensus_reason": reason, "records": [r.as_dict() for r in records],
                "citation_states": [citation_state(r) for r in records], "sources": loads(claim["sources"], [])}

    def overview(self) -> dict:
        """Counts of claims by knowledge layer and status, for dashboards (local, cheap)."""
        rows = self.app.db.query("SELECT status, COUNT(*) AS n FROM claims GROUP BY status")
        by_status = {r["status"] or "user-asserted": r["n"] for r in rows}
        layers: dict[str, int] = {}
        for status, n in by_status.items():
            layer = knowledge_layer(status)
            layers[layer] = layers.get(layer, 0) + n
        checked = self.app.db.one("SELECT COUNT(DISTINCT claim_id) AS n FROM claim_evidence")["n"]
        return {"by_status": by_status, "by_layer": layers, "checked": checked,
                "total": sum(by_status.values())}


def _line_text(ev) -> str:
    """The evidence line exactly as it is in the note."""
    if ev.raw:
        return ev.raw
    return format_evidence_line(ev.verdict, f"[[{ev.target}]]" if ev.target else None, location=ev.location,
                                quote=ev.quote, attrs=ev.attrs)


def citation_state(record: EvidenceRecord) -> dict:
    """Where a citation stands on the ladder: identified, exists, retrieved, supports or contradicts the claim."""
    if record.verdict in ("supports", "contradicts"):
        state = record.verdict
    elif record.verdict in ("partial", "not-addressed"):
        state = "retrieved"
    else:
        state = "unverifiable"
    labels = {"supports": "Its text supports the claim", "contradicts": "Its text contradicts the claim",
              "retrieved": "Its text was read, but does not clearly state the claim",
              "unverifiable": "Its text could not be read, so the claim cannot be checked now"}
    return {"source_id": record.source_id, "state": state, "label": labels[state], "basis": record.basis}
