"""Citation checking and evidence labelling for generated answers.

Deterministic post-processing of every model answer:

* ``[n]`` must refer to a source that was actually retrieved and shown to the model, and ``[Nn]`` to
  a note that was actually provided. Anything else is removed and reported, so an answer can never
  carry an invented reference number.
* DOIs, PMIDs, arXiv ids and NCT numbers written in the answer text that are *not* among the
  retrieved sources are flagged as unverified (and can be checked against the registries).
* Each paragraph is labelled ``cited`` (supported by retrieved evidence), ``synthesis`` (the model's
  own reasoning, no citation) or ``speculation`` (explicitly marked as such), so the interface can
  show the difference between retrieved evidence, AI synthesis and speculation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..vault.markdown import wikilink

# Not preceded by "_", a digit or a lone letter (x[1], arr_2[3] are indexing, not citations).
_REF_GROUP = re.compile(r"(?<![_0-9])(?<!\b[A-Za-z])\[((?:N?\d{1,3})(?:\s*(?:,|;|–|-|—)\s*N?\d{1,3})*)\](?!\()")
_SPECULATION = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?\s*(?:speculation|speculative|hypothesis|hypothetically)\b", re.I)
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>\])]+", re.I)
_PMID = re.compile(r"\bPMID:?\s*(\d{4,9})\b", re.I)
_ARXIV = re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I)
_NCT = re.compile(r"\b(NCT\d{8})\b", re.I)


@dataclass
class CitationReport:
    text: str
    used_sources: list[int] = field(default_factory=list)
    used_notes: list[int] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unknown_identifiers: list[dict] = field(default_factory=list)
    segments: list[dict] = field(default_factory=list)

    def stats(self) -> dict:
        counts = {"cited": 0, "synthesis": 0, "speculation": 0}
        for seg in self.segments:
            counts[seg["label"]] = counts.get(seg["label"], 0) + 1
        return counts


def _expand(group: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"\s*[,;]\s*", group):
        rng = re.match(r"^(N?)(\d{1,3})\s*[–\-—]\s*(N?)(\d{1,3})$", part)
        if rng and rng.group(1) == rng.group(3):
            lo, hi = int(rng.group(2)), int(rng.group(4))
            if 0 < lo <= hi and hi - lo <= 20:
                out.extend(f"{rng.group(1)}{i}" for i in range(lo, hi + 1))
                continue
        out.append(part.strip())
    return out


def check_citations(text: str, *, source_numbers: set[int], note_numbers: set[int],
                    known_identifiers: set[str]) -> CitationReport:
    report = CitationReport(text=text)
    used_s: list[int] = []
    used_n: list[int] = []

    def repl(match: re.Match) -> str:
        kept = []
        for ref in _expand(match.group(1)):
            if ref.startswith("N"):
                num = int(ref[1:])
                if num in note_numbers:
                    kept.append(ref)
                    if num not in used_n:
                        used_n.append(num)
                else:
                    report.removed.append(f"[{ref}]")
            else:
                num = int(ref)
                if num in source_numbers:
                    kept.append(ref)
                    if num not in used_s:
                        used_s.append(num)
                else:
                    report.removed.append(f"[{ref}]")
        return "".join(f"[{k}]" for k in kept)

    # Never touch code blocks or inline code (array indices such as x[1] are not citations).
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    for i in range(0, len(parts), 2):
        parts[i] = _REF_GROUP.sub(repl, parts[i])
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", parts[i])
        parts[i] = re.sub(r"[ \t]+([.,;:])", r"\1", parts[i])
    cleaned = "".join(parts)
    report.text = cleaned
    report.used_sources, report.used_notes = used_s, used_n

    known = {k.lower() for k in known_identifiers}
    for pattern, kind in ((_DOI, "doi"), (_PMID, "pmid"), (_ARXIV, "arxiv"), (_NCT, "nct")):
        for m in pattern.finditer(cleaned):
            value = (m.group(1) if pattern.groups else m.group(0)).rstrip(".,;)")
            key = f"{kind}:{value.lower()}"
            if key not in known and not any(x["value"].lower() == value.lower() for x in report.unknown_identifiers):
                report.unknown_identifiers.append({"kind": kind, "value": value, "status": "not among retrieved sources"})
    report.segments = segment(cleaned)
    return report


def segment(text: str) -> list[dict]:
    """Label each paragraph or list item as cited / synthesis / speculation."""
    out = []
    in_code = False
    block: list[str] = []

    def flush():
        if not block:
            return
        para = "\n".join(block).strip()
        block.clear()
        if not para or re.match(r"^#{1,6}\s", para):
            return
        if _SPECULATION.search(para):
            label = "speculation"
        elif _REF_GROUP.search(para):
            label = "cited"
        else:
            label = "synthesis"
        out.append({"label": label, "text": para})

    for line in (text or "").split("\n"):
        if line.strip().startswith(("```", "~~~")):
            in_code = not in_code
            block.append(line)
            if not in_code:
                flush()
            continue
        if in_code:
            block.append(line)
            continue
        if not line.strip():
            flush()
            continue
        if re.match(r"^#{1,6}\s", line):
            flush()  # headings structure the answer; they are not statements
            continue
        if re.match(r"^\s*([-*+]|\d+[.)])\s+", line):
            flush()
        block.append(line)
    flush()
    return out


def to_vault_markdown(text: str, *, sources: dict[int, dict], notes: dict[int, dict]) -> str:
    """Rewrite ``[n]``/``[Nn]`` for Obsidian: footnotes to source notes and wikilinks to notes."""

    def repl(match: re.Match) -> str:
        out = []
        for ref in _expand(match.group(1)):
            if ref.startswith("N"):
                note = notes.get(int(ref[1:]))
                if note and note.get("path"):
                    out.append(f"({wikilink(note['path'], note['title'])})")
                elif note:
                    out.append(f"({note['title']})")
            else:
                src = sources.get(int(ref))
                if src and src.get("note_id"):
                    out.append(f"[^{src['note_id']}]")
                elif src:
                    out.append(f"({src.get('citation', '')})")
        return "".join(out)

    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    for i in range(0, len(parts), 2):
        parts[i] = _REF_GROUP.sub(repl, parts[i])
    return "".join(parts)
