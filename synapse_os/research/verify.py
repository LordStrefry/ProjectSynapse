"""Citation verification.

A citation is "verified" only when its identifier resolves in the authoritative registry (Crossref for
DOIs, PubMed for PMIDs, arXiv, ClinicalTrials.gov) *and* the registered title matches the cited title.
Anything else is reported honestly: not found, title mismatch (a typical sign of a fabricated or
garbled citation), malformed identifier, or unverifiable right now (offline).
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..util import normalize_name
from .connectors import ArXiv, ClinicalTrials, Crossref, PubMed
from .http import NetworkUnavailable, SourceHTTPError
from .models import ARXIV_RE, DOI_RE, NCT_RE, PMID_RE, clean_doi

IDENT_PATTERNS = {
    "doi": re.compile(r"\b(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\s\"<>\])]+)", re.I),
    "pmid": re.compile(r"\bPMID:?\s*(\d{4,9})\b", re.I),
    "arxiv": re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I),
    "nct": re.compile(r"\b(NCT\d{8})\b"),
}


def title_similarity(a: str, b: str) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    na, nb = re.sub(r"[^\w ]", "", na), re.sub(r"[^\w ]", "", nb)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def find_identifiers(text: str) -> list[tuple[str, str]]:
    out = []
    for kind, pattern in IDENT_PATTERNS.items():
        for m in pattern.finditer(text or ""):
            value = m.group(1).rstrip(".,;)]")
            if kind == "doi":
                value = clean_doi(value) or value
            out.append((kind, value))
    return list(dict.fromkeys(out))


def format_valid(kind: str, value: str) -> bool:
    if kind == "doi":
        return bool(DOI_RE.fullmatch(value or ""))
    if kind == "pmid":
        return bool(PMID_RE.match(value or ""))
    if kind == "arxiv":
        return bool(ARXIV_RE.match(value or ""))
    if kind == "nct":
        return bool(NCT_RE.match(value or ""))
    return False


class CitationVerifier:
    def __init__(self, connectors: dict):
        self.connectors = connectors

    def _lookup(self, kind: str, value: str):
        if kind == "doi":
            return self.connectors["crossref"].lookup(value)
        if kind == "pmid":
            recs = self.connectors["pubmed"].fetch([value])
            return recs[0] if recs else None
        if kind == "arxiv":
            return self.connectors["arxiv"].lookup(value)
        if kind == "nct":
            return self.connectors["clinicaltrials"].lookup(value)
        return None

    def verify(self, kind: str, value: str, claimed_title: str | None = None) -> dict:
        result = {"kind": kind, "value": value, "status": "unverifiable", "registered_title": None, "similarity": None}
        if not format_valid(kind, value):
            result["status"] = "malformed"
            return result
        try:
            record = self._lookup(kind, value)
        except NetworkUnavailable as exc:
            result["detail"] = str(exc)
            return result
        except SourceHTTPError as exc:
            result["status"] = "not-found" if exc.status == 404 else "unverifiable"
            result["detail"] = str(exc)
            return result
        if record is None or not record.title:
            result["status"] = "not-found"
            return result
        result["registered_title"] = record.title
        result["retracted"] = bool(record.retracted or record.extra.get("is_retracted"))
        if claimed_title:
            sim = title_similarity(claimed_title, record.title)
            result["similarity"] = round(sim, 3)
            result["status"] = "verified" if sim >= 0.8 else "title-mismatch"
        else:
            result["status"] = "exists"
        return result


__all__ = ["CitationVerifier", "find_identifiers", "format_valid", "title_similarity", "Crossref", "PubMed", "ArXiv",
           "ClinicalTrials"]
