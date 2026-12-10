"""The SYNAPSE note format: plain Obsidian Markdown with a few conventions.

A managed note looks like this (every part is optional for hand-written notes)::

    ---
    id: knw_k3j9x2m1qa
    type: concept
    title: Antibody-Dependent Enhancement
    aliases: [ADE]
    domain: immunology
    domains: [immunology, virology]
    status: source-supported
    privacy: personal
    sources: [src_7h2k9d3m1q]
    created: 2026-12-09T22:41:00Z
    updated: 2026-12-09T22:41:00Z
    synapse: 1
    ---
    # Antibody-Dependent Enhancement

    > [!abstract] Summary
    > One-paragraph summary.

    ## Notes
    Free text written by the human. SYNAPSE never rewrites this section.

    ## Claims
    - A factual statement.[^src_7h2k9d3m1q] [evidence:: cohort] [status:: source-supported] ^c-k3j9x2m1

    ## Relationships
    - associated_with:: [[Severe Dengue]] [confidence:: 0.8] [sources:: src_7h2k9d3m1q] [status:: accepted]

    ## Open Questions
    - [ ] Does it occur after vaccination? ^q-2m9x7d1k

    ## Sources
    [^src_7h2k9d3m1q]: [[Katzelnick 2017 - Antibody-dependent enhancement of severe dengue disease in humans]]

    ## History
    - 2026-12-09 22:41 - Created from [[2026-12-09 ADE in dengue]] (provider: extractive)

Inline fields use the Dataview ``[key:: value]`` syntax so they stay readable (and queryable)
inside Obsidian. Claims carry Obsidian block IDs (``^c-...``) so they can be linked directly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

import yaml

from ..util import iso, new_block_id, normalize_name, parse_iso, utcnow

SECTION_NAMES = {
    "notes": ("notes", "my notes"),
    "claims": ("claims", "key claims"),
    "relationships": ("relationships", "relations", "connections"),
    "questions": ("open questions", "questions", "research questions"),
    "sources": ("sources", "references"),
    "history": ("history", "revision history", "changelog"),
}
CANONICAL_ORDER = ["notes", "claims", "relationships", "questions", "sources", "history"]
CANONICAL_TITLES = {
    "notes": "Notes",
    "claims": "Claims",
    "relationships": "Relationships",
    "questions": "Open Questions",
    "sources": "Sources",
    "history": "History",
}

CLAIM_ATTR_ORDER = ["evidence", "status", "certainty", "confidence", "sources", "by", "added", "supersedes",
                    "contradicts", "note"]
EVIDENCE_ATTR_ORDER = ["checked", "method", "score", "review", "by", "note"]
# Verdicts an evidence line under a claim can carry ("partly-supports" is accepted as a spelling of "partial").
EVIDENCE_VERDICTS = ("supports", "partial", "contradicts", "not-addressed", "unverifiable")
REL_ATTR_ORDER = ["confidence", "evidence", "status", "sources", "by", "note"]

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\[\]\n]*)\]\(([^()\s]+?\.md)(?:#[^)]*)?\)")
_BLOCK_ID_RE = re.compile(r"\s\^([A-Za-z0-9][A-Za-z0-9-]*)\s*$")
_FOOTNOTE_REF_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([^\]\s]+)\]:\s*(.*)$")
_LIST_ITEM_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
# An evidence line under a claim:  "    - supports:: [[Source note]] · abstract: Results · “quoted text” [checked:: …]"
_EVIDENCE_RE = re.compile(r"^(\s+)[-*+]\s+(supports|partial|partly[ -]supports|contradicts|not[ -]addressed|"
                          r"unverifiable)::\s*(.*)$", re.I)
_QUOTE_RE = re.compile(r"[“\"](.+?)[”\"](?=\s*(?:\[|$))")
_TASK_RE = re.compile(r"^(\s*)[-*+]\s+\[([ xX/\-])\]\s+(.*)$")
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_TAG_RE = re.compile(r"(?<![\w/#&\]\)\\])#([A-Za-z_][\w/\-]*)")
_REL_LINE_RE = re.compile(r"^\s*[-*+]\s+([A-Za-z][A-Za-z0-9_ \-]*?)::\s*(.+)$")
_FIELD_START_RE = re.compile(r"\[([A-Za-z_][\w\-]*)::\s*")
_SR_COMMENT_RE = re.compile(r"<!--SR:!(\d{4}-\d{2}-\d{2}),(\d+),(\d+)-->")
_CALLOUT_RE = re.compile(r"^>\s*\[!(\w+)\][+-]?\s*(.*)$")
_DUE_RE = re.compile(r"(?:📅\s*(\d{4}-\d{2}-\d{2})|\[due::\s*(\d{4}-\d{2}-\d{2})\])")
# Obsidian Tasks writes the date a task was done as "✅ 2026-01-31"; Dataview's task format uses [completion:: ...].
DONE_DATE_RE = re.compile(r"(?:✅\s*(\d{4}-\d{2}-\d{2})|\[completion::\s*(\d{4}-\d{2}-\d{2})\])")
# A checkbox under one of these headings is a milestone or an objective of a project, not a to-do.
TASK_SECTION_KINDS = {"milestones": "milestone", "milestone": "milestone", "objectives": "objective",
                      "objective": "objective", "goals": "objective", "goal": "objective"}


# ============================================================================ frontmatter

class _FrontmatterDumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_FrontmatterDumper.add_representer(str, _str_presenter)


def split_frontmatter(text: str) -> tuple[dict | None, str | None, str, str | None]:
    """Return ``(data, raw_yaml, body, error)``. Malformed YAML never raises."""
    if text.startswith("﻿"):
        text = text[1:]
    if not text.startswith("---"):
        return None, None, text, None
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return None, None, text, None
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            raw = "\n".join(lines[1:index])
            body = "\n".join(lines[index + 1 :])
            try:
                data = yaml.safe_load(raw) if raw.strip() else {}
            except yaml.YAMLError as exc:
                return None, raw, body, f"invalid YAML frontmatter: {exc}".splitlines()[0]
            if data is None:
                data = {}
            if not isinstance(data, dict):
                return None, raw, body, "frontmatter is not a mapping"
            return _normalize_fm(data), raw, body, None
    return None, None, text, None


def _normalize_fm(data: dict) -> dict:
    out = {}
    for key, value in data.items():
        out[str(key)] = _normalize_value(value)
    return out


def _normalize_value(value: Any) -> Any:
    import datetime as _dt

    if isinstance(value, _dt.datetime):
        return iso(value)
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, list):
        return [_normalize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _normalize_value(v) for k, v in value.items()}
    return value


def dump_frontmatter(data: dict) -> str:
    if not data:
        return ""
    text = yaml.dump(data, Dumper=_FrontmatterDumper, sort_keys=False, allow_unicode=True,
                     default_flow_style=False, width=1000)
    return f"---\n{text}---\n"


def as_list(value: Any) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [v for v in value if v is not None and v != ""]
    if isinstance(value, str) and "," in value and not value.startswith("[["):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [value]


# ============================================================================ inline helpers

def parse_inline_fields(line: str) -> tuple[dict[str, str], str]:
    """Extract Dataview-style ``[key:: value]`` fields (bracket-aware, so ``[sources:: [[A]]]`` works).

    Returns the fields and the line with the fields removed.
    """
    fields: dict[str, str] = {}
    out = []
    pos = 0
    while True:
        match = _FIELD_START_RE.search(line, pos)
        if not match:
            out.append(line[pos:])
            break
        start = match.start()
        if start > 0 and line[start - 1] == "[":  # part of a [[wikilink]]
            out.append(line[pos : match.end()])
            pos = match.end()
            continue
        depth = 0
        end = None
        i = match.end()
        while i < len(line):
            ch = line[i]
            if ch == "[":
                depth += 1
            elif ch == "]":
                if depth == 0:
                    end = i
                    break
                depth -= 1
            i += 1
        if end is None:
            out.append(line[pos:])
            break
        out.append(line[pos:start])
        key = match.group(1).lower()
        value = line[match.end() : end].strip()
        fields[key] = value
        pos = end + 1
    remainder = re.sub(r"[ \t]{2,}", " ", "".join(out)).rstrip()
    return fields, remainder


def parse_evidence_line(match: "re.Match[str]", line_no: int) -> "ClaimEvidence":
    verdict = match.group(2).lower().replace(" ", "-")
    verdict = {"partly-supports": "partial", "not-addressed": "not-addressed"}.get(verdict, verdict)
    attrs, rest = parse_inline_fields(match.group(3))
    target = None
    wl = _WIKILINK_RE.search(rest)
    if wl:
        target = link_name(split_wikilink(wl.group(2))[0])
        rest = rest[: wl.start()] + rest[wl.end():]
    quote = None
    qm = _QUOTE_RE.search(rest)
    if qm:
        quote = qm.group(1).strip()
        rest = rest[: qm.start()] + rest[qm.end():]
    location = " ".join(p.strip() for p in rest.split("·") if p.strip()) or None
    return ClaimEvidence(verdict, target, location, quote, attrs, line_no, raw=match.group(0))


def clean_quote(text: str, limit: int = 420) -> str:
    """A quote safe to put on one Markdown line between curly quotes."""
    text = re.sub(r"\s+", " ", text or "").strip()
    text = text.replace("[", "(").replace("]", ")").replace("::", ":").replace("“", '"').replace("”", '"')
    text = re.sub(r"\s\^(?=\S+$)", " ", text)
    return text[:limit]


def format_evidence_line(verdict: str, link: str | None, *, location: str | None = None, quote: str | None = None,
                         attrs: dict[str, Any] | None = None, indent: str = "    ") -> str:
    parts = [f"{indent}- {verdict}::"]
    if link:
        parts.append(link)
    if location:
        parts.append(f"· {clean_quote(location, 80)}")
    if quote:
        parts.append(f"· \u201c{clean_quote(quote)}\u201d")
    fields = format_inline_fields(attrs or {}, EVIDENCE_ATTR_ORDER)
    if fields:
        parts.append(fields)
    return " ".join(parts)


def format_inline_fields(attrs: dict[str, Any], order: list[str]) -> str:
    parts = []
    keys = [k for k in order if k in attrs] + sorted(k for k in attrs if k not in order)
    for key in keys:
        value = attrs[key]
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, float):
            value = f"{value:.2f}"
        elif isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        value = str(value).replace("]", ")").replace("\n", " ") if "[[" not in str(value) else str(value)
        parts.append(f"[{key}:: {value}]")
    return " ".join(parts)


def split_wikilink(inner: str) -> tuple[str, str | None, str | None]:
    """``Target#Heading|Alias`` -> (target, heading, alias)."""
    alias = None
    if "|" in inner:
        inner, alias = inner.split("|", 1)
        alias = alias.strip() or None
    heading = None
    if "#" in inner:
        inner, heading = inner.split("#", 1)
        heading = heading.strip() or None
    target = inner.strip()
    if target.lower().endswith(".md"):
        target = target[:-3]
    return target, heading, alias


def link_name(target: str) -> str:
    """Wikilink targets may include folders (``Folder/Note``); Obsidian matches on the last part."""
    return target.replace("\\", "/").split("/")[-1].strip()


def strip_markdown(text: str) -> str:
    """Plain text for search indexes and embeddings."""
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"!\[\[[^\]]*\]\]", " ", text)

    def _wl(match: re.Match) -> str:
        target, heading, alias = split_wikilink(match.group(2))
        return alias or link_name(target) or (heading or "")

    text = _WIKILINK_RE.sub(_wl, text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[[A-Za-z_][\w\-]*::[^\]]*\]", " ", text)
    text = re.sub(r"^\s*[-*+]\s+[A-Za-z][\w \-]*::\s*", "- ", text, flags=re.M)
    text = re.sub(r"\[\^[^\]]+\]:?", " ", text)
    text = re.sub(r"\s\^[A-Za-z0-9-]+\s*$", "", text, flags=re.M)
    text = re.sub(r"^>\s*\[![\w-]+\][+-]?\s*", "", text, flags=re.M)
    text = re.sub(r"^>\s?", "", text, flags=re.M)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+\[[ xX/\-]\]\s+", "- ", text, flags=re.M)
    text = re.sub(r"(\*\*|__|~~|==)", "", text)
    text = re.sub(r"(?<!\w)[*_](?=\S)([^*_\n]+?)(?<=\S)[*_](?!\w)", r"\1", text)
    text = re.sub(r"`{1,3}", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def link_target(path: str) -> str:
    """The name Obsidian resolves a [[wikilink]] by: the file name without folder or extension."""
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def wikilink(path: str, title: str | None = None) -> str:
    """A link that works in Obsidian even when the note's title contains characters a file name cannot."""
    target = link_target(path)
    if not title or normalize_name(title) == normalize_name(target):
        return f"[[{target}]]"
    display = re.sub(r"[\[\]|]", "", title).strip()
    return f"[[{target}|{display}]]" if display else f"[[{target}]]"


def embeddable_markdown(text: str, *, min_heading: int = 4) -> str:
    """Make arbitrary Markdown (an AI answer, a pasted question) safe to embed inside a SYNAPSE note.

    Embedded text must not be able to change the structure of the note around it: headings are demoted
    below ``min_heading`` (so an answer containing "## Sources" cannot become the note's Sources
    section), footnote definitions are neutralised, block IDs and frontmatter fences are escaped, and an
    unclosed code fence is closed.
    """
    out = []
    fence = None
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        fm = _FENCE_RE.match(line)
        if fence:
            out.append(line)
            if fm and fm.group(1) == fence:
                fence = None
            continue
        if fm:
            fence = fm.group(1)
            out.append(line)
            continue
        hm = re.match(r"^(#{1,6})([ \t]+.*)$", line)
        if hm:
            level = min(6, max(len(hm.group(1)), min_heading))
            line = "#" * level + hm.group(2)
        elif _FOOTNOTE_DEF_RE.match(line):
            line = "\\" + line
        elif line.strip() == "---":
            line = "***"
        # Checkboxes would become tasks and #words would become tags of the surrounding note.
        line = _TASK_RE.sub(lambda m: f"{m.group(1)}- {'☑' if m.group(2).lower() == 'x' else '☐'} {m.group(3)}", line)
        parts = line.split("`")
        for j in range(0, len(parts), 2):
            parts[j] = _TAG_RE.sub(lambda m: "\\#" + m.group(1), parts[j])
        line = "`".join(parts)
        line = _BLOCK_ID_RE.sub(lambda m: m.group(0).replace("^", "\\^"), line)
        out.append(line)
    if fence:
        out.append(fence)
    return "\n".join(out).strip("\n")


def untrusted_markdown(text: str, *, min_heading: int = 4) -> str:
    """Like :func:`embeddable_markdown`, for text from outside (documents, web pages, imports).

    Additionally neutralises things that would act when the note is merely *viewed* in Obsidian or
    change the knowledge graph: raw HTML (iframes, images loading remote URLs), image embeds and
    wikilinks are escaped so they display as text.
    """
    safe = embeddable_markdown(text, min_heading=min_heading)
    out = []
    fence = None
    for line in safe.split("\n"):
        fm = _FENCE_RE.match(line)
        if fence:
            out.append(line)
            if fm and fm.group(1) == fence:
                fence = None
            continue
        if fm:
            fence = fm.group(1)
            out.append(line)
            continue
        parts = line.split("`")
        for j in range(0, len(parts), 2):
            parts[j] = (parts[j].replace("<", "&lt;").replace("[[", "\\[\\[").replace("![", "!\\["))
        out.append("`".join(parts))
    return "\n".join(out)


# ============================================================================ parsed structures

@dataclass
class Section:
    key: str | None          # canonical key (claims, relationships, ...) or None
    title: str
    level: int
    heading_line: int        # index of the heading line in body lines (-1 for preamble)
    start: int               # first content line
    end: int                 # exclusive


@dataclass
class WikiLink:
    target: str
    heading: str | None
    alias: str | None
    line: int
    embed: bool = False
    section: str | None = None


@dataclass
class ClaimEvidence:
    """One source's verdict on a claim, written as an indented line under the claim."""

    verdict: str
    target: str | None        # link name of the source note
    location: str | None
    quote: str | None
    attrs: dict[str, str]
    line: int
    raw: str = ""  # the line exactly as it is in the note

    @property
    def by(self) -> str:
        """"synapse" for lines SYNAPSE wrote (they carry a method), "user" for lines you wrote or took over."""
        who = (self.attrs.get("by") or "").strip().lower()
        if who in ("me", "user", "you"):
            return "user"
        return "synapse" if self.attrs.get("method") else "user"

    @property
    def basis(self) -> str:
        loc = (self.location or "").lower()
        if self.by == "user" and not loc:
            return "user"
        if loc.startswith("full text"):
            return "full-text"
        if loc.startswith(("page", "document", "p.")):
            return "document"
        if loc.startswith("title"):
            return "title"
        return "abstract"


@dataclass
class Claim:
    text: str
    block_id: str | None
    attrs: dict[str, str]
    source_refs: list[str]
    line: int
    evidence: list[ClaimEvidence] = field(default_factory=list)


@dataclass
class Relation:
    rel: str
    target: str
    attrs: dict[str, str]
    line: int
    raw_target: str = ""


@dataclass
class Question:
    text: str
    block_id: str | None
    answered: bool
    line: int


@dataclass
class Task:
    text: str
    done: bool
    due: str | None
    line: int


def task_kind(sections: list[Section], line: int) -> str:
    """"milestone" or "objective" for a checkbox under such a heading (at any depth below it), else "task"."""
    containing = sorted((sec for sec in sections if sec.level >= 2 and sec.start <= line < sec.end),
                        key=lambda sec: -sec.level)
    for sec in containing:
        kind = TASK_SECTION_KINDS.get(sec.title.strip().lower())
        if kind:
            return kind
    return "task"


@dataclass
class Flashcard:
    front: str
    back: str
    due: str | None
    interval: int | None
    ease: int | None
    line: int


@dataclass
class ParsedNote:
    path: str
    frontmatter: dict
    body: str
    title: str
    h1: str | None
    sections: list[Section]
    wikilinks: list[WikiLink]
    claims: list[Claim]
    relations: list[Relation]
    questions: list[Question]
    tasks: list[Task]
    footnotes: dict[str, str]
    tags: list[str]
    summary: str | None
    plain_text: str
    flashcards: list[Flashcard] = field(default_factory=list)
    parse_error: str | None = None

    @property
    def note_id(self) -> str | None:
        value = self.frontmatter.get("id")
        return str(value) if value else None

    @property
    def note_type(self) -> str:
        return str(self.frontmatter.get("type") or "note")


# ============================================================================ scanning

def _scan_lines(lines: list[str]) -> tuple[list[bool], list[tuple[int, int, str]]]:
    """Return (in_code flags per line, headings as (line, level, title))."""
    in_code = [False] * len(lines)
    headings = []
    fence = None
    for i, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if fence:
            in_code[i] = True
            if m and m.group(1) == fence:
                fence = None
            continue
        if m:
            fence = m.group(1)
            in_code[i] = True
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            headings.append((i, len(hm.group(1)), hm.group(2).strip()))
    return in_code, headings


def section_key(title: str) -> str | None:
    lowered = normalize_name(re.sub(r"[^\w\s-]", "", title))
    for key, names in SECTION_NAMES.items():
        if lowered in names:
            return key
    return None


def compute_sections(lines: list[str]) -> list[Section]:
    _in_code, headings = _scan_lines(lines)
    sections: list[Section] = []
    first = headings[0][0] if headings else len(lines)
    sections.append(Section(None, "", 0, -1, 0, first))
    for idx, (line_no, level, title) in enumerate(headings):
        end = len(lines)
        for later_line, later_level, _ in headings[idx + 1 :]:
            if later_level <= level:
                end = later_line
                break
        # Only level-2/3 headings name SYNAPSE sections; deeper ones belong to embedded content.
        sections.append(Section(section_key(title) if 2 <= level <= 3 else None, title, level, line_no, line_no + 1, end))
    return sections


def _section_for_line(sections: list[Section], line_no: int) -> Section | None:
    best = None
    for sec in sections:
        if sec.heading_line < line_no < sec.end or (sec.heading_line == -1 and line_no < sec.end):
            if best is None or sec.level >= best.level:
                best = sec
    return best


def parse_note(text: str, path: str = "") -> ParsedNote:
    fm, _raw, body, error = split_frontmatter(text)
    frontmatter = fm or {}
    lines = body.split("\n")
    in_code, headings = _scan_lines(lines)
    sections = compute_sections(lines)

    h1 = next((title for (_ln, level, title) in headings if level == 1), None)
    filename_title = path.rsplit("/", 1)[-1][:-3] if path.endswith(".md") else path.rsplit("/", 1)[-1]
    title = str(frontmatter.get("title") or h1 or filename_title or "Untitled").strip()

    wikilinks: list[WikiLink] = []
    claims: list[Claim] = []
    relations: list[Relation] = []
    questions: list[Question] = []
    tasks: list[Task] = []
    footnotes: dict[str, str] = {}
    flashcards: list[Flashcard] = []
    tags: list[str] = []

    for value in as_list(frontmatter.get("tags")):
        tag = str(value).lstrip("#").strip()
        if tag:
            tags.append(tag)

    for i, line in enumerate(lines):
        if in_code[i]:
            continue
        sec = _section_for_line(sections, i)
        sec_key = sec.key if sec else None
        for m in _WIKILINK_RE.finditer(line):
            target, heading, alias = split_wikilink(m.group(2))
            if target:
                wikilinks.append(WikiLink(target, heading, alias, i, embed=bool(m.group(1)), section=sec_key))
        for m in _MD_LINK_RE.finditer(line):
            from urllib.parse import unquote

            target = unquote(m.group(2))
            if "://" not in target:
                wikilinks.append(WikiLink(target[:-3], None, m.group(1) or None, i, section=sec_key))
        if not _HEADING_RE.match(line):
            for m in _TAG_RE.finditer(_INLINE_CODE_RE.sub(" ", line)):
                tag = m.group(1).rstrip("/")
                if not tag.replace("/", "").replace("-", "").replace("_", "").isdigit():
                    tags.append(tag)
        fm_def = _FOOTNOTE_DEF_RE.match(line)
        if fm_def:
            footnotes[fm_def.group(1)] = fm_def.group(2).strip()
            continue

        task = _TASK_RE.match(line)
        if sec_key == "questions":
            item = task or _LIST_ITEM_RE.match(line)
            if item and len(item.group(1)) == 0:
                content = item.group(3) if task else item.group(2)
                answered = bool(task and task.group(2).lower() == "x")
                bid_m = _BLOCK_ID_RE.search(content)
                block_id = bid_m.group(1) if bid_m else None
                content = _BLOCK_ID_RE.sub("", content).strip()
                if content:
                    questions.append(Question(content, block_id, answered, i))
            continue
        if task:
            content = task.group(3)
            due_m = _DUE_RE.search(content)
            due = (due_m.group(1) or due_m.group(2)) if due_m else None
            tasks.append(Task(_BLOCK_ID_RE.sub("", content).strip(), task.group(2).lower() == "x", due, i))
            continue

        if sec_key == "claims":
            ev = _EVIDENCE_RE.match(line)
            if ev and claims:
                claims[-1].evidence.append(parse_evidence_line(ev, i))
                continue
            item = _LIST_ITEM_RE.match(line)
            if item and len(item.group(1)) == 0:
                content = item.group(2)
                bid_m = _BLOCK_ID_RE.search(content)
                block_id = bid_m.group(1) if bid_m else None
                content = _BLOCK_ID_RE.sub("", content)
                attrs, content = parse_inline_fields(content)
                refs = _FOOTNOTE_REF_RE.findall(content)
                content = _FOOTNOTE_REF_RE.sub("", content).strip()
                if content:
                    claims.append(Claim(content, block_id, attrs, refs, i))
            continue

        if sec_key == "relationships":
            rm = _REL_LINE_RE.match(line)
            if rm:
                rel = rm.group(1).strip().lower().replace(" ", "_").replace("-", "_")
                rest = rm.group(2)
                attrs, rest = parse_inline_fields(rest)
                wl = _WIKILINK_RE.search(rest)
                if wl:
                    target, _heading, _alias = split_wikilink(wl.group(2))
                else:
                    target = rest.strip().strip("[]").strip()
                if target:
                    relations.append(Relation(rel, link_name(target), attrs, i, raw_target=target))
            continue

        if "::" in line and not line.lstrip().startswith(("-", "*", "+", ">", "|")):
            # Spaced-repetition single-line card "front::back" (Obsidian Spaced Repetition plugin).
            if frontmatter.get("type") == "deck":
                front, _, back = line.partition("::")
                sr = _SR_COMMENT_RE.search(back)
                back_clean = _SR_COMMENT_RE.sub("", back).strip()
                if front.strip() and back_clean:
                    flashcards.append(Flashcard(
                        front.strip(), back_clean,
                        sr.group(1) if sr else None,
                        int(sr.group(2)) if sr else None,
                        int(sr.group(3)) if sr else None,
                        i,
                    ))

    summary = frontmatter.get("summary") if isinstance(frontmatter.get("summary"), str) else None
    if not summary:
        summary = _extract_summary(lines, in_code)

    plain_body = strip_markdown(body)
    return ParsedNote(
        path=path, frontmatter=frontmatter, body=body, title=title, h1=h1, sections=sections,
        wikilinks=wikilinks, claims=claims, relations=relations, questions=questions, tasks=tasks,
        footnotes=footnotes, tags=_dedupe(tags), summary=summary, plain_text=plain_body,
        flashcards=flashcards, parse_error=error,
    )


def _extract_summary(lines: list[str], in_code: list[bool]) -> str | None:
    # 1. A summary/abstract callout near the top.
    for i, line in enumerate(lines[:40]):
        if in_code[i]:
            continue
        cm = _CALLOUT_RE.match(line.strip())
        if cm and cm.group(1).lower() in ("abstract", "summary", "tldr"):
            collected = []
            for follow in lines[i + 1 :]:
                if not follow.startswith(">"):
                    break
                collected.append(follow.lstrip(">").strip())
            text = " ".join(c for c in collected if c).strip()
            if text:
                return text
    # 2. First prose paragraph.
    para: list[str] = []
    for i, line in enumerate(lines):
        if in_code[i]:
            if para:
                break
            continue
        stripped = line.strip()
        if not stripped:
            if para:
                break
            continue
        if stripped.startswith(("#", ">", "-", "*", "|", "[^", "!", "<")) or re.match(r"^\d+\.", stripped):
            if para:
                break
            continue
        para.append(stripped)
    text = " ".join(para).strip()
    return strip_markdown(text)[:600] if text else None


def _dedupe(items: Iterable[str]) -> list[str]:
    seen = set()
    out = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


# ============================================================================ editable document

class NoteDocument:
    """A mutable view of a note used for minimal, structure-aware edits.

    Every edit touches only the lines it needs to; the rest of the file is preserved byte-for-byte
    (apart from frontmatter, which is re-serialized when changed).
    """

    def __init__(self, frontmatter: dict | None, body: str, *, raw_frontmatter: str | None = None):
        self.frontmatter: dict = dict(frontmatter or {})
        self._raw_frontmatter = raw_frontmatter
        self._fm_dirty = False
        self.lines: list[str] = body.split("\n")

    @classmethod
    def from_text(cls, text: str) -> "NoteDocument":
        fm, raw, body, error = split_frontmatter(text)
        if error:
            raise ValueError(error)
        doc = cls(fm, body, raw_frontmatter=raw)
        return doc

    # ------------------------------------------------------------------ rendering
    def render(self) -> str:
        body = "\n".join(self.lines)
        if not self.frontmatter and self._raw_frontmatter is None:
            return body
        if not self._fm_dirty and self._raw_frontmatter is not None:
            fm_text = f"---\n{self._raw_frontmatter}\n---\n" if self._raw_frontmatter else "---\n---\n"
        else:
            fm_text = dump_frontmatter(self.frontmatter)
        return fm_text + body

    # ------------------------------------------------------------------ frontmatter
    def set_fm(self, key: str, value: Any) -> bool:
        if self.frontmatter.get(key) == value:
            return False
        self.frontmatter[key] = value
        self._fm_dirty = True
        return True

    def del_fm(self, key: str) -> bool:
        if key in self.frontmatter:
            del self.frontmatter[key]
            self._fm_dirty = True
            return True
        return False

    def add_fm_list(self, key: str, values: Iterable[Any]) -> bool:
        current = as_list(self.frontmatter.get(key))
        lowered = {str(v).casefold() for v in current}
        changed = False
        for value in values:
            if value is None or value == "":
                continue
            if str(value).casefold() not in lowered:
                current.append(value)
                lowered.add(str(value).casefold())
                changed = True
        if changed or key not in self.frontmatter:
            self.frontmatter[key] = current
            self._fm_dirty = True
        return changed

    def remove_fm_list(self, key: str, values: Iterable[Any]) -> bool:
        current = as_list(self.frontmatter.get(key))
        drop = {str(v).casefold() for v in values}
        kept = [v for v in current if str(v).casefold() not in drop]
        if len(kept) != len(current):
            self.frontmatter[key] = kept
            self._fm_dirty = True
            return True
        return False

    def touch(self) -> None:
        self.set_fm("updated", iso())

    # ------------------------------------------------------------------ sections
    def sections(self) -> list[Section]:
        return compute_sections(self.lines)

    def find_section(self, key: str) -> Section | None:
        for sec in self.sections():
            if sec.key == key:
                return sec
        return None

    def ensure_section(self, key: str) -> Section:
        existing = self.find_section(key)
        if existing:
            return existing
        title = CANONICAL_TITLES[key]
        order = CANONICAL_ORDER.index(key)
        insert_at = None
        for later_key in CANONICAL_ORDER[order + 1 :]:
            later = self.find_section(later_key)
            if later:
                insert_at = later.heading_line
                break
        block = [f"## {title}", ""]
        if insert_at is None:
            while self.lines and self.lines[-1].strip() == "":
                self.lines.pop()
            self.lines.extend(["", *block])
        else:
            if insert_at > 0 and self.lines[insert_at - 1].strip() != "":
                block.insert(0, "")
            self.lines[insert_at:insert_at] = block
        found = self.find_section(key)
        assert found is not None
        return found

    def _section_insert_index(self, sec: Section) -> int:
        """Index just after the last non-blank line of a section (before trailing blank lines)."""
        idx = sec.end
        while idx > sec.start and self.lines[idx - 1].strip() == "":
            idx -= 1
        return idx

    def append_to_section(self, key: str, new_lines: list[str]) -> None:
        sec = self.ensure_section(key)
        idx = self._section_insert_index(sec)
        self.lines[idx:idx] = new_lines
        # Keep one blank line between this section and the next heading.
        after = idx + len(new_lines)
        if after < len(self.lines) and self.lines[after].strip() != "" and self.lines[after].lstrip().startswith("#"):
            self.lines.insert(after, "")

    def find_titled_section(self, title: str, level: int = 2) -> Section | None:
        wanted = normalize_name(title)
        for sec in self.sections():
            if sec.level == level and normalize_name(sec.title) == wanted:
                return sec
        return None

    def ensure_titled_section(self, title: str, level: int = 2) -> Section:
        """Find or create a free-form section (e.g. "Transcript"), placed before SYNAPSE's managed sections."""
        existing = self.find_titled_section(title, level)
        if existing:
            return existing
        insert_at = None
        for key in ("claims", "relationships", "questions", "sources", "history"):
            later = self.find_section(key)
            if later and (insert_at is None or later.heading_line < insert_at):
                insert_at = later.heading_line
        block = ["#" * level + f" {title}", ""]
        if insert_at is None:
            while self.lines and self.lines[-1].strip() == "":
                self.lines.pop()
            self.lines.extend(["", *block])
        else:
            if insert_at > 0 and self.lines[insert_at - 1].strip() != "":
                block.insert(0, "")
            self.lines[insert_at:insert_at] = block
        found = self.find_titled_section(title, level)
        assert found is not None
        return found

    def append_to_titled_section(self, title: str, new_lines: list[str], level: int = 2) -> None:
        sec = self.ensure_titled_section(title, level)
        idx = self._section_insert_index(sec)
        if new_lines and new_lines[0].lstrip().startswith("#") and (idx == sec.start or self.lines[idx - 1].strip() != ""):
            new_lines = ["", *new_lines]
        self.lines[idx:idx] = new_lines
        after = idx + len(new_lines)
        if after < len(self.lines) and self.lines[after].strip() != "" and self.lines[after].lstrip().startswith("#"):
            self.lines.insert(after, "")

    def replace_titled_section(self, title: str, new_lines: list[str], level: int = 2) -> bool:
        sec = self.ensure_titled_section(title, level)
        end = sec.end
        while end > sec.start and self.lines[end - 1].strip() == "":
            end -= 1
        current = self.lines[sec.start:end]
        while current and current[0].strip() == "":
            current = current[1:]
        if current == new_lines:
            return False
        block = ["", *new_lines] if new_lines else []
        self.lines[sec.start:end] = block
        return True

    def section_text(self, key: str) -> str:
        sec = self.find_section(key)
        if not sec:
            return ""
        return "\n".join(self.lines[sec.start : sec.end]).strip()

    # ------------------------------------------------------------------ claims
    def claims(self) -> list[Claim]:
        return parse_note(self.render(), "").claims if self.find_section("claims") else []

    def _claim_lines(self) -> list[tuple[int, str]]:
        sec = self.find_section("claims")
        if not sec:
            return []
        out = []
        for i in range(sec.start, sec.end):
            item = _LIST_ITEM_RE.match(self.lines[i])
            if item and len(item.group(1)) == 0:
                out.append((i, item.group(2)))
        return out

    def add_claim(self, text: str, *, sources: list[str] | None = None, status: str = "unverified",
                  evidence: str | None = None, confidence: float | None = None, by: str | None = None,
                  block_id: str | None = None, extra: dict[str, Any] | None = None) -> tuple[str, bool]:
        """Add a claim unless an equivalent one exists. Returns (block_id, created)."""
        text = re.sub(r"\s+", " ", text).strip()
        norm = normalize_name(text)
        for line_no, content in self._claim_lines():
            bid_m = _BLOCK_ID_RE.search(content)
            stripped = _BLOCK_ID_RE.sub("", content)
            _attrs, stripped = parse_inline_fields(stripped)
            stripped = _FOOTNOTE_REF_RE.sub("", stripped).strip()
            if normalize_name(stripped) == norm:
                existing_id = bid_m.group(1) if bid_m else None
                if sources:
                    self._merge_claim_sources(line_no, sources)
                if not existing_id:
                    existing_id = new_block_id("c")
                    self.lines[line_no] = self.lines[line_no].rstrip() + f" ^{existing_id}"
                return existing_id, False
        block_id = block_id or new_block_id("c")
        refs = "".join(f"[^{s}]" for s in (sources or []))
        attrs: dict[str, Any] = {"evidence": evidence, "status": status, "confidence": confidence, "by": by,
                                 "added": utcnow().strftime("%Y-%m-%d")}
        if extra:
            attrs.update(extra)
        fields = format_inline_fields(attrs, CLAIM_ATTR_ORDER)
        line = f"- {text}{refs}" + (f" {fields}" if fields else "") + f" ^{block_id}"
        self.append_to_section("claims", [line])
        return block_id, True

    def ensure_claim_block_id(self, text: str) -> str | None:
        """The block id of the claim whose text matches, adding one if it has none. None if no claim matches."""
        norm = normalize_name(re.sub(r"\s+", " ", text).strip())
        for line_no, content in self._claim_lines():
            bid_m = _BLOCK_ID_RE.search(content)
            stripped = _BLOCK_ID_RE.sub("", content)
            _attrs, stripped = parse_inline_fields(stripped)
            stripped = _FOOTNOTE_REF_RE.sub("", stripped).strip()
            if normalize_name(stripped) != norm:
                continue
            if bid_m:
                return bid_m.group(1)
            block_id = new_block_id("c")
            self.lines[line_no] = self.lines[line_no].rstrip() + f" ^{block_id}"
            return block_id
        return None

    def _merge_claim_sources(self, line_no: int, sources: list[str]) -> None:
        line = self.lines[line_no]
        existing = set(_FOOTNOTE_REF_RE.findall(line))
        missing = [s for s in sources if s not in existing]
        if not missing:
            return
        bid_m = _BLOCK_ID_RE.search(line)
        suffix = line[bid_m.start():] if bid_m else ""
        core = line[: bid_m.start()] if bid_m else line
        attrs, text_part = parse_inline_fields(core)
        text_part = text_part.rstrip() + "".join(f"[^{s}]" for s in missing)
        fields = format_inline_fields(attrs, CLAIM_ATTR_ORDER)
        self.lines[line_no] = text_part + (f" {fields}" if fields else "") + suffix

    def find_claim_line(self, block_id: str) -> int | None:
        for line_no, content in self._claim_lines():
            bid_m = _BLOCK_ID_RE.search(content)
            if bid_m and bid_m.group(1) == block_id:
                return line_no
        return None

    def update_claim(self, block_id: str, *, text: str | None = None, **attrs: Any) -> bool:
        line_no = self.find_claim_line(block_id)
        if line_no is None:
            return False
        line = self.lines[line_no]
        item = _LIST_ITEM_RE.match(line)
        content = item.group(2) if item else line
        content = _BLOCK_ID_RE.sub("", content)
        current_attrs, body = parse_inline_fields(content)
        refs = _FOOTNOTE_REF_RE.findall(body)
        body = _FOOTNOTE_REF_RE.sub("", body).strip()
        if text is not None:
            body = re.sub(r"\s+", " ", text).strip()
        for key, value in attrs.items():
            if value is None:
                current_attrs.pop(key, None)
            else:
                current_attrs[key] = value
        fields = format_inline_fields(current_attrs, CLAIM_ATTR_ORDER)
        new_line = f"- {body}{''.join(f'[^{r}]' for r in refs)}" + (f" {fields}" if fields else "") + f" ^{block_id}"
        if new_line != line:
            self.lines[line_no] = new_line
            return True
        return False

    def claim_evidence_lines(self, block_id: str) -> list[tuple[int, "ClaimEvidence"]]:
        """The evidence lines directly under a claim (indented list items with a verdict)."""
        line_no = self.find_claim_line(block_id)
        if line_no is None:
            return []
        out = []
        i = line_no + 1
        while i < len(self.lines):
            ev = _EVIDENCE_RE.match(self.lines[i])
            if ev:
                out.append((i, parse_evidence_line(ev, i)))
                i += 1
                continue
            if re.match(r"^\s{2,}\S", self.lines[i]):  # another continuation line of the claim
                i += 1
                continue
            break
        return out

    def set_claim_evidence(self, block_id: str, new_lines: list[str]) -> bool:
        """Replace the evidence lines SYNAPSE wrote under a claim. Lines you wrote yourself are kept as they are."""
        line_no = self.find_claim_line(block_id)
        if line_no is None:
            return False
        existing = self.claim_evidence_lines(block_id)
        keep_user = [self.lines[i] for i, ev in existing if ev.by == "user"]
        managed_idx = [i for i, ev in existing if ev.by != "user"]
        before = list(self.lines)
        for i in sorted(managed_idx, reverse=True):
            del self.lines[i]
        # Insert after the claim and any continuation lines that remain (user evidence first, then SYNAPSE's).
        insert_at = line_no + 1
        while insert_at < len(self.lines) and re.match(r"^\s{2,}\S", self.lines[insert_at]):
            insert_at += 1
        user_set = set(keep_user)
        additions = [ln for ln in new_lines if ln not in user_set]
        self.lines[insert_at:insert_at] = additions
        return self.lines != before

    def remove_claim(self, block_id: str) -> bool:
        line_no = self.find_claim_line(block_id)
        if line_no is None:
            return False
        del self.lines[line_no]
        # Remove indented continuation lines that belonged to the claim.
        while line_no < len(self.lines) and re.match(r"^\s{2,}\S", self.lines[line_no]):
            del self.lines[line_no]
        return True

    # ------------------------------------------------------------------ relations
    def _relation_lines(self) -> list[tuple[int, str, str, dict[str, str]]]:
        sec = self.find_section("relationships")
        if not sec:
            return []
        out = []
        for i in range(sec.start, sec.end):
            rm = _REL_LINE_RE.match(self.lines[i])
            if not rm:
                continue
            rel = rm.group(1).strip().lower().replace(" ", "_").replace("-", "_")
            attrs, rest = parse_inline_fields(rm.group(2))
            wl = _WIKILINK_RE.search(rest)
            target = split_wikilink(wl.group(2))[0] if wl else rest.strip()
            out.append((i, rel, link_name(target), attrs))
        return out

    def find_relation(self, rel: str, target: str) -> tuple[int, dict[str, str]] | None:
        norm = normalize_name(target)
        for line_no, r, t, attrs in self._relation_lines():
            if r == rel and normalize_name(t) == norm:
                return line_no, attrs
        return None

    def relations(self) -> list[tuple[str, str, dict[str, str]]]:
        return [(r, t, a) for (_i, r, t, a) in self._relation_lines()]

    def add_relation(self, rel: str, target: str, **attrs: Any) -> bool:
        """Add or merge a typed relationship. Returns True if the document changed."""
        rel = rel.strip().lower().replace(" ", "_").replace("-", "_")
        existing = self.find_relation(rel, target)
        if existing:
            line_no, current = existing
            changed = False
            new_sources = attrs.get("sources")
            if new_sources:
                merged = [s.strip() for s in str(current.get("sources", "")).split(",") if s.strip()]
                for s in (new_sources if isinstance(new_sources, list) else [new_sources]):
                    if s not in merged:
                        merged.append(s)
                        changed = True
                current["sources"] = ", ".join(merged)
            # Upgrade status (proposed -> accepted) or confidence, never silently downgrade.
            if attrs.get("status") == "accepted" and current.get("status") == "proposed":
                current["status"] = "accepted"
                changed = True
            if changed:
                self.lines[line_no] = self._format_relation(rel, target, current)
            return changed
        clean = {k: v for k, v in attrs.items() if v not in (None, "", [])}
        self.append_to_section("relationships", [self._format_relation(rel, target, clean)])
        return True

    @staticmethod
    def _format_relation(rel: str, target: str, attrs: dict[str, Any]) -> str:
        fields = format_inline_fields(attrs, REL_ATTR_ORDER)
        return f"- {rel}:: [[{target}]]" + (f" {fields}" if fields else "")

    def update_relation(self, rel: str, target: str, **attrs: Any) -> bool:
        existing = self.find_relation(rel, target)
        if not existing:
            return False
        line_no, current = existing
        for key, value in attrs.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        new_line = self._format_relation(rel, target, current)
        if new_line != self.lines[line_no]:
            self.lines[line_no] = new_line
            return True
        return False

    def remove_relation(self, rel: str | None, target: str) -> int:
        """Remove relationship lines to ``target`` (all types when ``rel`` is None)."""
        norm = normalize_name(target)
        removed = 0
        for line_no, r, t, _attrs in reversed(self._relation_lines()):
            if normalize_name(t) == norm and (rel is None or r == rel):
                del self.lines[line_no]
                removed += 1
        return removed

    # ------------------------------------------------------------------ questions
    def add_question(self, text: str) -> tuple[str, bool]:
        text = re.sub(r"\s+", " ", text).strip()
        norm = normalize_name(text.rstrip("?"))
        sec = self.find_section("questions")
        if sec:
            for i in range(sec.start, sec.end):
                line = self.lines[i]
                if normalize_name(_BLOCK_ID_RE.sub("", re.sub(r"^\s*[-*+]\s+(\[[ xX]\]\s+)?", "", line)).strip().rstrip("?")) == norm:
                    bid = _BLOCK_ID_RE.search(line)
                    return (bid.group(1) if bid else ""), False
        qid = new_block_id("q")
        self.append_to_section("questions", [f"- [ ] {text} ^{qid}"])
        return qid, True

    def set_question_answered(self, qid: str, answered: bool = True) -> bool:
        sec = self.find_section("questions")
        if not sec:
            return False
        for i in range(sec.start, sec.end):
            line = self.lines[i]
            bid = _BLOCK_ID_RE.search(line)
            if bid and bid.group(1) == qid:
                new = re.sub(r"^(\s*[-*+]\s+)\[[ xX]\]", r"\1[x]" if answered else r"\1[ ]", line)
                if new == line and not re.match(r"^\s*[-*+]\s+\[", line):
                    new = re.sub(r"^(\s*[-*+]\s+)", r"\1[x] " if answered else r"\1[ ] ", line)
                self.lines[i] = new
                return new != line
        return False

    # ------------------------------------------------------------------ footnotes / sources
    def ensure_footnote(self, label: str, text: str) -> bool:
        for line in self.lines:
            m = _FOOTNOTE_DEF_RE.match(line)
            if m and m.group(1) == label:
                return False
        self.append_to_section("sources", [f"[^{label}]: {text}"])
        return True

    def remove_footnote(self, label: str) -> bool:
        for i, line in enumerate(self.lines):
            m = _FOOTNOTE_DEF_RE.match(line)
            if m and m.group(1) == label:
                del self.lines[i]
                return True
        return False

    def strip_footnote_refs(self, label: str) -> int:
        count = 0
        pattern = re.compile(r"\[\^" + re.escape(label) + r"\](?!:)")
        for i, line in enumerate(self.lines):
            new, n = pattern.subn("", line)
            if n:
                self.lines[i] = new
                count += n
        return count

    # ------------------------------------------------------------------ history
    def add_history(self, text: str) -> None:
        stamp = utcnow().strftime("%Y-%m-%d %H:%M")
        self.append_to_section("history", [f"- {stamp} UTC — {text}"])

    # ------------------------------------------------------------------ summary
    def get_summary(self) -> str | None:
        return _extract_summary(self.lines, _scan_lines(self.lines)[0])

    def summary_callout_range(self) -> tuple[int, int] | None:
        in_code, _ = _scan_lines(self.lines)
        for i, line in enumerate(self.lines[:60]):
            if in_code[i]:
                continue
            cm = _CALLOUT_RE.match(line.strip())
            if cm and cm.group(1).lower() in ("abstract", "summary", "tldr"):
                end = i + 1
                while end < len(self.lines) and self.lines[end].startswith(">"):
                    end += 1
                return i, end
        return None

    def set_summary(self, text: str, label: str = "Summary") -> None:
        block = [f"> [!abstract] {label}"] + [f"> {ln}" if ln.strip() else ">" for ln in text.strip().split("\n")]
        rng = self.summary_callout_range()
        if rng:
            self.lines[rng[0] : rng[1]] = block
            return
        # Insert after the H1 (and the blank line following it) when there is one, else at the top.
        _in_code, headings = _scan_lines(self.lines)
        h1 = next((ln for (ln, level, _t) in headings if level == 1), None)
        at = (h1 + 1) if h1 is not None else 0
        if at < len(self.lines) and at > 0 and self.lines[at].strip() == "":
            at += 1
        insert = list(block)
        if at > 0 and self.lines[at - 1].strip():
            insert.insert(0, "")
        if at >= len(self.lines) or self.lines[at].strip():
            insert.append("")
        self.lines[at:at] = insert


def parse_sr_due(value: str | None):
    return parse_iso(value) if value else None
