"""Bibliographic source records shared by every research connector."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from ..util import normalize_name, short_hash

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
PMID_RE = re.compile(r"^\d{1,9}$")
PMCID_RE = re.compile(r"^PMC\d{4,10}$", re.I)
ARXIV_RE = re.compile(r"^(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?$", re.I)
NCT_RE = re.compile(r"^NCT\d{8}$", re.I)


def clean_doi(value: str | None) -> str | None:
    if not value:
        return None
    value = str(value).strip()
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value, flags=re.I)
    m = DOI_RE.search(value)
    if not m:
        return None
    return m.group(1).rstrip(".,;)]").lower()


def clean_pmid(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip().rsplit("/", 1)[-1]
    return value if PMID_RE.match(value) else None


def clean_pmcid(value) -> str | None:
    if not value:
        return None
    value = str(value).strip().rsplit("/", 1)[-1].upper()
    if value.isdigit():
        value = "PMC" + value
    return value if PMCID_RE.match(value) else None


def clean_arxiv(value) -> str | None:
    if not value:
        return None
    value = re.sub(r"^(?:https?://arxiv\.org/abs/|arxiv:)", "", str(value).strip(), flags=re.I)
    return value if ARXIV_RE.match(value) else None


@dataclass
class SourceRecord:
    title: str
    provider: str
    kind: str = "article"          # article | preprint | trial | reference | web | guideline | dataset | book
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    published: str | None = None
    venue: str | None = None
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    arxiv: str | None = None
    nct: str | None = None
    url: str | None = None
    abstract: str | None = None
    publication_types: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    study_design: str | None = None
    design_basis: str | None = None
    evidence_level: str | None = None
    peer_reviewed: bool | None = None
    retracted: bool = False
    open_access: bool | None = None
    oa_url: str | None = None
    cited_by: int | None = None
    language: str | None = None
    retrieved: str | None = None
    providers: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    relevance: float = 0.0
    injection_flag: bool = False

    def __post_init__(self):
        self.doi = clean_doi(self.doi)
        self.pmid = clean_pmid(self.pmid)
        self.pmcid = clean_pmcid(self.pmcid)
        self.arxiv = clean_arxiv(self.arxiv)
        if self.nct:
            self.nct = self.nct.upper() if NCT_RE.match(self.nct) else None
        if self.provider and self.provider not in self.providers:
            self.providers.append(self.provider)
        self.title = re.sub(r"\s+", " ", (self.title or "").strip()).rstrip(".")

    # ------------------------------------------------------------------ identity
    def key(self) -> str:
        if self.doi:
            return "doi:" + self.doi
        if self.pmid:
            return "pmid:" + self.pmid
        if self.arxiv:
            return "arxiv:" + re.sub(r"v\d+$", "", self.arxiv.lower())
        if self.nct:
            return "nct:" + self.nct
        if self.url and self.kind in ("web", "reference", "guideline"):
            return "url:" + self.url.split("#")[0].rstrip("/").lower()
        return "title:" + short_hash(normalize_name(self.title) + f"|{self.year or ''}", 16)

    def alt_keys(self) -> set[str]:
        keys = {self.key()}
        for prefix, value in (("doi:", self.doi), ("pmid:", self.pmid), ("nct:", self.nct)):
            if value:
                keys.add(prefix + value)
        if self.arxiv:
            keys.add("arxiv:" + re.sub(r"v\d+$", "", self.arxiv.lower()))
        if self.title:
            keys.add("title:" + short_hash(normalize_name(self.title) + f"|{self.year or ''}", 16))
        return keys

    def merge(self, other: "SourceRecord") -> None:
        """Fill gaps from another provider's record for the same work (never overwrite with blanks)."""
        for name in ("doi", "pmid", "pmcid", "arxiv", "nct", "venue", "published", "year", "url", "oa_url",
                     "language", "cited_by", "open_access", "peer_reviewed"):
            if getattr(self, name) in (None, "", []) and getattr(other, name) not in (None, "", []):
                setattr(self, name, getattr(other, name))
        if other.abstract and len(other.abstract) > len(self.abstract or ""):
            self.abstract = other.abstract
        if not self.authors and other.authors:
            self.authors = other.authors
        if other.cited_by and (self.cited_by or 0) < other.cited_by:
            self.cited_by = other.cited_by
        self.retracted = self.retracted or other.retracted
        self.injection_flag = self.injection_flag or other.injection_flag
        self.publication_types = list(dict.fromkeys(self.publication_types + other.publication_types))
        self.keywords = list(dict.fromkeys(self.keywords + other.keywords))
        self.providers = list(dict.fromkeys(self.providers + other.providers))
        if self.kind == "preprint" and other.kind == "article" and other.peer_reviewed:
            self.kind, self.peer_reviewed = "article", True

    # ------------------------------------------------------------------ presentation
    @staticmethod
    def surname(name: str) -> str:
        """Surname from "Jane Doe", "Doe, Jane" or the citation style "Doe JA" used by PubMed/Europe PMC."""
        name = (name or "").strip()
        if "," in name:
            return name.split(",")[0].strip()
        parts = name.split()
        if not parts:
            return ""
        if len(parts) >= 2 and re.fullmatch(r"(?:[A-Z]\.?){1,3}", parts[-1]):
            return " ".join(parts[:-1])
        return parts[-1]

    def short_authors(self) -> str:
        if not self.authors:
            return ""
        first = self.surname(self.authors[0])
        if len(self.authors) > 2:
            return first + " et al."
        if len(self.authors) == 2:
            return f"{first} & {self.surname(self.authors[1])}"
        return first

    def citation(self) -> str:
        parts = []
        authors = self.short_authors()
        if authors:
            parts.append(authors)
        if self.year:
            parts.append(f"({self.year})")
        parts.append(self.title + ".")
        if self.venue:
            parts.append(f"*{self.venue}*.")
        ident = (f"doi:{self.doi}" if self.doi else f"PMID {self.pmid}" if self.pmid else
                 f"arXiv:{self.arxiv}" if self.arxiv else self.nct or self.url or "")
        if ident:
            parts.append(ident)
        return " ".join(parts)

    def best_url(self) -> str | None:
        if self.doi:
            return f"https://doi.org/{self.doi}"
        if self.pmid:
            return f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"
        if self.arxiv:
            return f"https://arxiv.org/abs/{self.arxiv}"
        if self.nct:
            return f"https://clinicaltrials.gov/study/{self.nct}"
        return self.url

    def note_title(self) -> str:
        author = self.short_authors().replace(" et al.", "").split(" & ")[0]
        short = self.title if len(self.title) <= 80 else self.title[:77].rsplit(" ", 1)[0] + "…"
        prefix = f"{author} {self.year} - " if author and self.year else (f"{self.year} - " if self.year else "")
        return prefix + short

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SourceRecord":
        """Rebuild a record saved with :meth:`to_dict` (unknown keys are ignored)."""
        from dataclasses import fields as dc_fields

        names = {f.name for f in dc_fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in names})
