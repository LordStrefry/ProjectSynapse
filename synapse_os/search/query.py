"""Query parsing: free text plus filter operators.

Supported operators (combine freely)::

    type:concept   domain:virology   domain:life-sciences (a whole group)   tag:vaccines   #vaccines
    project:"Dengue Review"   status:disputed   privacy:public   after:2026-01   before:2026-06-30
    in:notes|claims|conversations|memories|sources   "exact phrase"   -excluded
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

from ..util import STOPWORDS

_OPERATORS = {"type", "domain", "tag", "project", "status", "privacy", "after", "before", "in", "evidence"}
_DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_TERM_RE = re.compile(r"[\w][\w'\-]*", re.UNICODE)


@dataclass
class ParsedQuery:
    raw: str = ""
    text: str = ""
    terms: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    privacy: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    after: str | None = None
    before: str | None = None
    scopes: list[str] = field(default_factory=list)

    @property
    def has_filters(self) -> bool:
        return bool(self.types or self.domains or self.tags or self.projects or self.statuses or self.privacy
                    or self.evidence or self.after or self.before)

    def describe(self) -> dict:
        return {k: v for k, v in {
            "text": self.text, "phrases": self.phrases, "excluded": self.excluded, "types": self.types,
            "domains": self.domains, "tags": self.tags, "projects": self.projects, "statuses": self.statuses,
            "privacy": self.privacy, "evidence": self.evidence, "after": self.after, "before": self.before,
            "scopes": self.scopes}.items() if v}


def _split(raw: str) -> list[str]:
    try:
        lexer = shlex.shlex(raw, posix=True)
        lexer.whitespace_split = True
        lexer.quotes = '"'
        lexer.commenters = ""
        return list(lexer)
    except ValueError:  # unbalanced quotes
        return raw.replace('"', " ").split()


def parse_query(raw: str) -> ParsedQuery:
    pq = ParsedQuery(raw=raw or "")
    free: list[str] = []
    quoted = set(re.findall(r'"([^"]+)"', raw or ""))
    for token in _split(raw or ""):
        if token in quoted and " " in token:
            pq.phrases.append(token)
            free.append(token)
            continue
        key, sep, value = token.partition(":")
        if sep and key.lower() in _OPERATORS and value:
            key = key.lower()
            if key in ("after", "before"):
                if _DATE_RE.match(value):
                    setattr(pq, key, value)
                continue
            target = {"type": pq.types, "domain": pq.domains, "tag": pq.tags, "project": pq.projects,
                      "status": pq.statuses, "privacy": pq.privacy, "in": pq.scopes, "evidence": pq.evidence}[key]
            target.extend(v for v in value.split(",") if v)
            continue
        if token.startswith("#") and len(token) > 1:
            pq.tags.append(token[1:])
            continue
        if token.startswith("-") and len(token) > 1:
            pq.excluded.append(token[1:])
            continue
        free.append(token)
    pq.text = " ".join(free).strip()
    words = [w.lower() for w in _TERM_RE.findall(" ".join(t for t in free if t not in pq.phrases))]
    content = [w for w in words if w not in STOPWORDS and len(w) > 1]
    pq.terms = list(dict.fromkeys(content or words))
    return pq


def fts_expression(pq: ParsedQuery, *, prefix_last: bool = True) -> str | None:
    """Build a safe FTS5 MATCH expression (every term is quoted, so user input cannot inject syntax)."""
    parts = ['"' + p.replace('"', '""') + '"' for p in pq.phrases]
    for i, term in enumerate(pq.terms):
        quoted = '"' + term.replace('"', '""') + '"'
        if prefix_last and i == len(pq.terms) - 1 and len(term) >= 3 and not pq.raw.endswith(" "):
            quoted += "*"
        parts.append(quoted)
    if not parts:
        return None
    expr = " OR ".join(parts)
    if pq.excluded:
        excluded = " OR ".join('"' + e.replace('"', '""') + '"' for e in pq.excluded)
        expr = f"({expr}) NOT ({excluded})"
    return expr
