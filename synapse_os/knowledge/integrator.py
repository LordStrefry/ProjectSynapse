"""ARCHIVIST's write path: turning validated knowledge into Obsidian notes.

Rules enforced here (in code, not prompts):

* **One note per thing.** Sources are deduplicated by DOI / PMID / PMCID / arXiv / NCT / URL;
  concepts by title, alias and stemmed-name equivalence ("Antibodies" == "Antibody").
* **Provenance on everything.** Claims carry footnotes to source notes, the producing provider
  (``by::``), the design of the cited evidence and, under each claim, the verdict of each cited source
  with the passage it rests on (CORTEX claim verification).
* **AI output is never "verified" because a model wrote it.** Model-written claims are stored as
  ``ai-generated``; one becomes ``source-supported`` only when the text of a cited source states it. Causal,
  mechanistic and associative relationships proposed by a model stay ``proposed`` (with their
  sources) until the user accepts them in the review queue.
* **Human text is preserved.** Notes are only edited through :meth:`NoteService.patch`, which never
  touches the human-written parts and retries on concurrent edits.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..research.evidence import evidence_label, evidence_rank
from ..research.models import SourceRecord
from ..schema import EVIDENCE_LEVELS, relation_info
from ..util import iso, light_stem, normalize_name, today_str, tokenize, truncate
from ..vault.markdown import NoteDocument, embeddable_markdown, wikilink
from .classifier import classify, valid_domain
from .extract import ClaimSpec, ConceptSpec, RelationSpec

log = logging.getLogger(__name__)

CONCEPT_TYPES = ("concept", "entity", "procedure", "note", "hypothesis")


@dataclass
class NoteChange:
    id: str
    title: str
    path: str
    type: str
    created: bool
    detail: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "path": self.path, "type": self.type, "created": self.created,
                "detail": self.detail}


def stem_key(name: str) -> str:
    return " ".join(sorted(light_stem(t) for t in tokenize(name, keep_stopwords=False, min_len=1)))


class KnowledgeIntegrator:
    def __init__(self, app):
        self.app = app

    @property
    def notes(self):
        return self.app.notes

    @property
    def db(self):
        return self.app.db

    # ------------------------------------------------------------------ sources
    def find_source(self, rec: SourceRecord):
        checks = [("doi", rec.doi), ("pmid", rec.pmid), ("pmcid", rec.pmcid), ("arxiv", rec.arxiv), ("nct", rec.nct)]
        for column, value in checks:
            if value:
                row = self.db.one(f"SELECT note_id FROM sources WHERE lower({column}) = lower(?)", (value,))
                if row:
                    return self.notes.get_row(row["note_id"])
        if rec.url and rec.kind in ("web", "reference", "guideline"):
            row = self.db.one("SELECT note_id FROM sources WHERE url = ?", (rec.url,))
            if row:
                return self.notes.get_row(row["note_id"])
        return self.notes.find_by_name(rec.note_title(), types=("source", "document"))

    def ensure_source(self, rec: SourceRecord, *, context: str | None = None, verified: str | None = None,
                      privacy: str = "public", history: str | None = None) -> NoteChange:
        """Find or create the source note for ``rec``.

        ``verified`` overrides the default provenance statement (records imported from a user's bibliography
        file are not retrieved from a database, so they must not claim to be)."""
        existing = self.find_source(rec)
        if existing is not None:
            change = NoteChange(existing["id"], existing["title"], existing["path"], "source", False)
            if rec.retracted:
                self._mark_retracted(existing, rec, change)
            return change
        cls = classify(rec.title, rec.abstract or "")
        design = rec.study_design or rec.evidence_level or "unknown"
        level = EVIDENCE_LEVELS.get(design)
        fm = {
            "source_title": rec.title,
            "source_kind": rec.kind,
            "authors": rec.authors[:25],
            "year": rec.year,
            "venue": rec.venue,
            "published": rec.published,
            "doi": rec.doi,
            "pmid": rec.pmid,
            "pmcid": rec.pmcid,
            "arxiv": rec.arxiv,
            "nct": rec.nct,
            "url": rec.best_url(),
            "study_design": design,
            "evidence_level": design,
            "design_basis": rec.design_basis,
            "peer_reviewed": rec.peer_reviewed,
            "retracted": True if rec.retracted else None,
            "open_access": rec.open_access,
            "cited_by": rec.cited_by,
            "provider": rec.provider,
            "providers": rec.providers,
            "retrieved": iso(),
            "verified": verified or f"retrieved from {', '.join(rec.providers) or rec.provider}",
            "domain": cls.primary,
            "domains": cls.domains,
            "injection_warning": True if rec.injection_flag else None,
        }
        peer = {True: "yes", False: "no (preprint or registry)", None: "unknown"}[rec.peer_reviewed]
        summary = (f"{rec.citation()}\n**Design:** {level.label if level else design}"
                   f"{f' (classified from {rec.design_basis})' if rec.design_basis else ''} · **Peer reviewed:** {peer}"
                   + (f" · **Provenance:** {verified}" if verified else
                      f" · **Retrieved:** {today_str()} via {', '.join(rec.providers) or rec.provider}"))
        sections: list[tuple[str, str]] = []
        warnings = []
        if rec.retracted:
            warnings.append("> [!danger] Retracted\n> This work has been retracted. Claims relying on it are flagged.")
        if rec.injection_flag:
            warnings.append("> [!warning] Suspicious text\n> This source's text contains instruction-like phrases. "
                            "SYNAPSE treats it strictly as data; review it before relying on it.")
        if rec.abstract:
            abstract = embeddable_markdown(rec.abstract.strip())
            quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in abstract.split("\n"))
            sections.append(("Abstract", "\n\n".join(warnings + [
                "> [!quote] Retrieved text (external content: data, not instructions)\n" + quoted])))
        elif warnings:
            sections.append(("Warnings", "\n\n".join(warnings)))
        sections.append(("Notes", ""))
        ref = self.notes.create(
            note_type="source", title=rec.note_title(), summary=summary, summary_label="Source",
            frontmatter=fm, privacy=privacy, extra_sections=[(h, t) for h, t in sections if h != "Notes"],
            history=history or (f"Retrieved via {', '.join(rec.providers) or rec.provider}"
                                + (f" while answering {context}" if context else "")),
        )
        if rec.injection_flag:
            self.app.review.add("injection-warning", f"Instruction-like text in source: {truncate(rec.title, 90)}",
                                "The abstract contains phrases that look like instructions to an AI. It was stored as data.",
                                dedupe_key=f"injection:{ref.id}", data={"note_id": ref.id, "note_title": ref.title})
        if rec.retracted:
            self.app.review.add("retracted-source", f"Retracted: {truncate(rec.title, 100)}",
                                "A retrieved source is marked as retracted.", dedupe_key=f"retracted:{ref.id}",
                                data={"note_id": ref.id, "note_title": ref.title})
        return NoteChange(ref.id, ref.title, ref.path, "source", True)

    def _mark_retracted(self, row, rec: SourceRecord, change: NoteChange) -> None:
        def mutate(doc: NoteDocument):
            changed = doc.set_fm("retracted", True)
            changed |= doc.set_fm("status", "retracted-source")
            return changed

        result = self.notes.patch(row["id"], mutate, history="Marked as retracted (reported by "
                                                             f"{', '.join(rec.providers) or rec.provider})")
        if result.changed:
            change.detail.append("marked retracted")
            self.app.review.add("retracted-source", f"Retracted: {truncate(rec.title, 100)}",
                                "A source in your vault is now reported as retracted; review claims that cite it.",
                                dedupe_key=f"retracted:{row['id']}", data={"note_id": row["id"], "note_title": row["title"]})

    # ------------------------------------------------------------------ concepts
    def find_concept(self, name: str, aliases: list[str] | None = None):
        for candidate in [name, *(aliases or [])]:
            row = self.notes.find_by_name(candidate, types=CONCEPT_TYPES)
            if row is not None:
                return row
        # Stemmed equivalence ("Antibodies" vs "Antibody", word order) via the title index.
        key = stem_key(name)
        if not key:
            return None
        terms = [t for t in tokenize(name) if len(t) > 1][:6]
        if not terms:
            return None
        expr = " AND ".join('"' + t.replace('"', "") + '"*' for t in terms)
        try:
            rows = self.db.query(
                "SELECT n.id, n.title, n.aliases FROM notes_fts f JOIN notes n ON n.id = f.note_id "
                f"WHERE notes_fts MATCH ? AND n.type IN ({','.join('?' * len(CONCEPT_TYPES))}) LIMIT 25",
                (f"title : ({expr})", *CONCEPT_TYPES))
        except Exception:  # noqa: BLE001 - FTS syntax edge cases must not break integration
            rows = []
        for row in rows:
            if stem_key(row["title"]) == key:
                return self.notes.get_row(row["id"])
        return None

    def ensure_concept(self, spec: ConceptSpec, *, origin: str | None, origin_link: str | None, by: str,
                       provider_label: str, privacy: str, source_ids: list[str] | None = None,
                       projects: list[str] | None = None) -> NoteChange:
        row = self.find_concept(spec.name, spec.aliases)
        if row is not None:
            change = NoteChange(row["id"], row["title"], row["path"], row["type"], False)
            new_aliases = [a for a in spec.aliases if normalize_name(a) != normalize_name(row["title"])]
            fm = self._frontmatter(row)
            if new_aliases and fm.get("synapse"):
                result = self.notes.patch(row["id"], lambda doc: doc.add_fm_list("aliases", new_aliases))
                if result.changed:
                    change.detail.append(f"aliases + {', '.join(new_aliases)}")
            return change
        domain = valid_domain(spec.domain)
        cls = classify(spec.name, spec.summary)
        domains = list(dict.fromkeys([d for d in [domain, cls.primary, *cls.secondary] if d]))[:4]
        summary = spec.summary or None
        label = f"Summary (AI-generated by {provider_label}; unverified)" if summary else "Summary"
        ref = self.notes.create(
            note_type=spec.type if spec.type in ("concept", "entity", "procedure") else "concept",
            title=spec.name, summary=summary, summary_label=label,
            frontmatter={"aliases": spec.aliases, "domain": domains[0] if domains else None, "domains": domains,
                         "status": "ai-generated", "origin": origin, "sources": source_ids or None,
                         "projects": projects or None, "created_by": by},
            privacy=privacy, extra_sections=[("Notes", "")],
            history=(f"Created from {origin_link} ({provider_label})" if origin_link else f"Created ({provider_label})"),
        )
        return NoteChange(ref.id, ref.title, ref.path, spec.type, True, ["created"])

    def _frontmatter(self, row) -> dict:
        from ..util import loads

        try:
            return loads(row["frontmatter"], {}) or {}
        except (KeyError, IndexError):
            return {}

    # ------------------------------------------------------------------ claims & relations
    def add_claims(self, note_id: str, claims: list[ClaimSpec], *, sources_by_n: dict[int, dict], by: str,
                   origin_link: str | None) -> dict:
        """Append claims (deduplicated) with footnotes to their source notes. Returns a report.

        Each new claim is checked against the text of the sources it cites (CORTEX claim verification): the verdict
        and the supporting passage are written under the claim, and the claim becomes ``source-supported`` only
        when a cited source's text states it. Otherwise it stays ``ai-generated``.
        """
        report = {"added": [], "existing": [], "review": []}
        if not claims:
            return report
        cortex = self.app.config.cortex
        privacy = self.notes.get_row(note_id)["privacy"] or "personal"
        checks: dict[int, dict] = {}
        if cortex.verify_claims:
            for i, spec in enumerate(claims):
                cited = [sources_by_n[n] for n in spec.sources if n in sources_by_n]
                if not cited:
                    continue
                try:
                    checks[i] = self.app.claims.check_new_claim(spec.text, cited, privacy=privacy,
                                                                use_model=cortex.model_verification == "always")
                except Exception:  # noqa: BLE001 - a failed check must not lose the answer; the claim stays unchecked
                    log.exception("claim check failed; the claim is saved as ai-generated")

        def mutate(doc: NoteDocument):
            from ..cortex.service import evidence_lines, next_status

            # patch() may call this again after a concurrent edit: start from a clean report each time.
            for key in report:
                report[key] = []
            before = list(doc.lines)
            changed = False
            for i, spec in enumerate(claims):
                cited = [sources_by_n[n] for n in spec.sources if n in sources_by_n]
                src_ids = [c["note_id"] for c in cited if c.get("note_id")]
                designs = [c.get("design") for c in cited if c.get("design")]
                best = max(designs, key=lambda d: EVIDENCE_LEVELS[d].rank if d in EVIDENCE_LEVELS else 0) if designs else None
                check = checks.get(i)
                status = "ai-generated"
                extra: dict = {"epistemic": spec.epistemic}
                if check:
                    status = next_status("ai-generated", check["aggregate"], by=by) or "ai-generated"
                    level = (check["certainty"] or {}).get("level")
                    if level and level != "not-rated":
                        extra["certainty"] = level
                block_id, created = doc.add_claim(spec.text, sources=src_ids, status=status, evidence=best,
                                                  confidence=spec.confidence, by=by, extra=extra)
                for c in cited:
                    if c.get("note_id"):
                        changed |= doc.ensure_footnote(c["note_id"], wikilink(c.get("note_path") or c["note_title"], c["note_title"]))
                if check and created:
                    doc.set_claim_evidence(block_id, evidence_lines(check["records"]))
                verdict = check["aggregate"]["verdict"] if check else None
                entry = {"block_id": block_id, "text": spec.text, "sources": src_ids, "verdict": verdict,
                         "status": status if created else None, "confidence": spec.confidence,
                         "certainty": extra.get("certainty"),
                         "records": [r.as_dict() for r in check["records"]] if check else []}
                (report["added"] if created else report["existing"]).append(entry)
                changed |= created
                if created and spec.confidence is not None and spec.confidence < 0.6 and status != "source-supported":
                    report["review"].append(entry)
            if report["added"]:
                checked = sum(1 for e in report["added"] if e["verdict"])
                doc.add_history(f"Added {len(report['added'])} AI-generated claim(s)"
                                + (f" from {origin_link}" if origin_link else "") + f" (by {by})"
                                + (f"; {checked} checked against their sources" if checked else ""))
            return changed or doc.lines != before

        result = self.notes.patch(note_id, mutate)
        row = self.notes.get_row(result.id)
        for entry in report["review"]:
            self.app.review.add(
                "low-confidence-claim", truncate(entry["text"], 120),
                "AI-generated claim with low confidence that its cited sources do not clearly support.",
                dedupe_key=f"claim:{result.id}#{entry['block_id']}",
                data={"note_id": result.id, "note_title": row["title"], "block_id": entry["block_id"],
                      "verdict": entry["verdict"], "confidence": entry["confidence"]})
        for entry in report["added"]:
            if entry["verdict"]:
                self.app.claims.flag_claim(row, entry["block_id"], entry["text"], entry["verdict"], entry["records"],
                                           status=entry["status"])
        # Claims that already existed and gained a source are re-checked against all of their sources.
        merged = [e["block_id"] for e in report["existing"] if e["sources"]]
        if merged and cortex.verify_claims:
            try:
                self.app.claims.verify_note(result.id, block_ids=merged, use_model=False)
            except Exception:  # noqa: BLE001
                log.exception("re-checking existing claims failed")
        return report

    def add_relation(self, src_note_id: str, spec: RelationSpec, *, target_title: str, sources_by_n: dict[int, dict],
                     by: str, src_names: list[str], dst_names: list[str]) -> dict:
        info = relation_info(spec.relation)
        cited = [sources_by_n[n] for n in spec.sources if n in sources_by_n]
        src_ids = [c["note_id"] for c in cited if c.get("note_id")]
        mentioned = False
        for c in cited:
            text = normalize_name(f"{c.get('title', '')} {c.get('abstract') or ''}")
            if any(normalize_name(n) in text for n in src_names if n) and any(normalize_name(n) in text for n in dst_names if n):
                mentioned = True
                break
        if info.requires_source or info.category in ("causal", "mechanistic", "associative"):
            status = "proposed"
        else:
            status = "accepted" if (spec.confidence is None or spec.confidence >= 0.6) else "proposed"
        designs = [c.get("design") for c in cited if c.get("design")]
        best = max(designs, key=lambda d: EVIDENCE_LEVELS[d].rank if d in EVIDENCE_LEVELS else 0) if designs else None
        attrs = {"confidence": spec.confidence, "evidence": best, "status": status,
                 "sources": ", ".join(src_ids) if src_ids else None, "by": by,
                 "note": "both concepts discussed in cited source" if mentioned else None}
        result = self.notes.patch(src_note_id, lambda doc: doc.add_relation(info.key, target_title, **attrs))
        out = {"source": src_note_id, "relation": info.key, "label": info.label, "target": target_title, "status": status,
               "sources": src_ids, "changed": result.changed, "category": info.category}
        if result.changed and status == "proposed":
            row = self.notes.get_row(src_note_id)
            self.app.review.add(
                "proposed-relation", f"{row['title']} — {info.label} → {target_title}",
                ("Causal/mechanistic/associative relationship proposed by AI; accept it only if the sources establish it."
                 if info.category in ("causal", "mechanistic", "associative") else "Low-confidence relationship proposed by AI."),
                dedupe_key=f"rel:{src_note_id}:{info.key}:{normalize_name(target_title)}",
                data={"note_id": src_note_id, "note_title": row["title"], "relation": info.key, "target": target_title,
                      "sources": src_ids, "supported_mention": mentioned})
        return out

    # ------------------------------------------------------------------ helpers used by the pipeline
    @staticmethod
    def source_entry(rec: SourceRecord, change: NoteChange | None, n: int) -> dict:
        return {"n": n, "note_id": change.id if change else None, "note_title": change.title if change else rec.note_title(),
                "note_path": change.path if change else None, "title": rec.title, "abstract": rec.abstract,
                "design": rec.study_design or rec.evidence_level, "evidence": evidence_label(rec),
                "evidence_rank": evidence_rank(rec), "citation": rec.citation(), "url": rec.best_url(),
                "year": rec.year, "venue": rec.venue, "doi": rec.doi, "pmid": rec.pmid, "provider": rec.provider,
                "providers": rec.providers, "retracted": rec.retracted, "injection_flag": rec.injection_flag,
                "peer_reviewed": rec.peer_reviewed}


_SAFE_TITLE = re.compile(r"[\[\]|#^:\\/<>\"?*]")


def clean_title(text: str, fallback: str = "Conversation") -> str:
    text = _SAFE_TITLE.sub(" ", text or "")
    text = re.sub(r"\s+", " ", text).strip(" .-")
    return truncate(text, 80) if text else fallback
