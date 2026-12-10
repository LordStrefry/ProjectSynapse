"""Model-free analysis of research papers: sections, identifiers, verbatim statistics, study design.

Everything reported here is either copied verbatim from the paper (with its page number) or computed
deterministically from it. Interpretation by a language model is produced separately and labelled as
such (see ``service.py``), and any number it states must appear in the paper.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from functools import lru_cache

from ..research.evidence import classify_design
from ..research.models import SourceRecord
from .extractors import Extracted

SECTION_PATTERNS = {
    "abstract": r"abstract|summary",
    "introduction": r"background|introduction",
    "methods": r"methods?|materials and methods|methodology|patients and methods|study design and methods|"
               r"study population and methods",
    "results": r"results|findings",
    "discussion": r"discussion",
    "limitations": r"limitations|strengths and limitations|study limitations|strengths and weaknesses",
    "conclusions": r"conclusions?|interpretation|concluding remarks",
    "references": r"references|bibliography|literature cited|works cited|reference list",
    "acknowledgements": r"acknowledg(?:e)?ments?|funding|conflicts? of interest|competing interests|"
                        r"declaration of (?:competing )?interests?|author contributions",
}
_HEADING = re.compile(
    r"^\s*(?:\d{1,2}(?:\.\d{1,2})*\.?\s+|[IVX]{1,4}\.\s+)?(?P<name>" + "|".join(f"(?:{p})" for p in SECTION_PATTERNS.values())
    + r")\s*[:.]?\s*$", re.I)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>,;]+[^\s\"<>,;.)\]])")
EFFECT_RE = re.compile(
    # Abbreviations are matched case-sensitively so that the word "or" in prose is not an odds ratio.
    r"(?P<measure>\b(?:adjusted\s+|(?-i:a))?(?-i:OR|HR|RR|IRR|PR|RD|MD|SMD|VE)\b|"
    r"(?:adjusted\s+)?(?:odds ratios?|hazard ratios?|risk ratios?|relative risks?|incidence rate ratios?|rate ratios?|"
    r"prevalence ratios?|risk differences?|mean differences?)|vaccine (?:efficacy|effectiveness))"
    r"[^\d\n]{0,40}?(?P<est>-?\d+(?:\.\d+)?)\s*%?\s*[(\[,;]?\s*(?:95\s*%|95%)\s*(?:CI|C\.I\.|confidence interval|CrI|UI)"
    r"\s*[:=,]?\s*(?P<lo>-?\d+(?:\.\d+)?)\s*%?\s*(?:-|–|—|to|,)\s*(?P<hi>-?\d+(?:\.\d+)?)", re.I)
P_RE = re.compile(r"\b[pP]\s*(?:[<>=≤≥]|&lt;|&gt;)\s*0?\.\d+")
N_RE = re.compile(r"(?:\b[nN]\s*=\s*(?P<n1>\d{1,3}(?:,\d{3})+|\d+)|(?P<n2>\d{1,3}(?:,\d{3})+|\d{2,})\s+"
                  r"(?:participants|patients|children|adults|cases|controls|subjects|individuals|women|men|households|"
                  r"respondents|infants|persons|people|residents|volunteers))")
MEASURE_NAMES = {"or": "OR", "odds ratio": "OR", "odds ratios": "OR", "hr": "HR", "hazard ratio": "HR",
                 "hazard ratios": "HR", "rr": "RR", "risk ratio": "RR", "risk ratios": "RR", "relative risk": "RR",
                 "relative risks": "RR", "irr": "IRR", "incidence rate ratio": "IRR", "incidence rate ratios": "IRR",
                 "rate ratio": "Rate ratio", "rate ratios": "Rate ratio", "pr": "PR", "prevalence ratio": "PR",
                 "prevalence ratios": "PR", "rd": "RD", "risk difference": "RD", "risk differences": "RD",
                 "md": "MD", "mean difference": "MD", "mean differences": "MD", "smd": "SMD", "ve": "VE",
                 "vaccine efficacy": "VE", "vaccine effectiveness": "VE"}


@dataclass
class Located:
    text: str
    page: int | None


@dataclass
class Effect:
    measure: str          # the term exactly as the document writes it (whitespace collapsed), e.g. "aOR"
    estimate: str
    lower: str
    upper: str
    context: str
    page: int | None
    kind: str = ""        # normalised name used for de-duplication, e.g. "adjusted OR"


@dataclass
class PaperAnalysis:
    is_paper: bool = False
    title: str | None = None
    doi: str | None = None
    keywords: list[str] = field(default_factory=list)
    sections: dict[str, Located] = field(default_factory=dict)
    effects: list[Effect] = field(default_factory=list)
    p_values: int = 0
    sample_sizes: list[Located] = field(default_factory=list)
    limitations: list[Located] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    reference_dois: list[str] = field(default_factory=list)
    design: str = "unknown"
    design_basis: str = ""

    def section(self, key: str) -> Located | None:
        return self.sections.get(key)


def _pages(ex: Extracted) -> list[str]:
    return ex.pages if ex.pages else [ex.text]


def find_sections(pages: list[str]) -> dict[str, Located]:
    """Split the text at recognised headings. Each section keeps the page on which it starts."""
    found: dict[str, Located] = {}
    current: str | None = None
    start_page: int | None = None
    buf: list[str] = []

    def flush():
        if current and buf:
            text = "\n".join(buf).strip()
            if text and (current not in found or len(found[current].text) < 80):
                found[current] = Located(text, start_page)

    for pno, page in enumerate(pages, 1):
        for line in page.split("\n"):
            stripped = line.strip()
            m = _HEADING.match(stripped) if len(stripped) < 60 else None
            if m:
                key = next(k for k, p in SECTION_PATTERNS.items() if re.fullmatch(p, m.group("name").strip(), re.I))
                flush()
                current, start_page, buf = key, pno, []
                continue
            if current:
                buf.append(line)
    flush()
    return found


def _inline_abstract(pages: list[str]) -> Located | None:
    head = "\n".join(pages[:2])
    m = re.search(r"\bAbstract\b[:.\s]*(.{200,4000}?)(?=\n\s*(?:\d\.?\s*)?(?:Introduction|Background|Keywords?|"
                  r"Key ?words)\b)", head, re.S | re.I)
    if m:
        return Located(m.group(1).strip(), 1)
    return None


def guess_title(ex: Extracted) -> str | None:
    if ex.title and 3 <= len(ex.title.split()) <= 40:
        return ex.title
    first = _pages(ex)[0] if _pages(ex) else ""
    lines = [ln.strip() for ln in first.split("\n") if ln.strip()]
    for i, line in enumerate(lines[:25]):
        words = line.split()
        if not (4 <= len(words) <= 30):
            continue
        if re.search(r"journal|doi|https?://|©|copyright|vol\.|volume|issn|received|accepted|published|"
                     r"license|open access|original (?:research|article)|research article|page \d", line, re.I):
            continue
        if re.search(r"\b(university|department|institute|school of|hospital|@)\b", line, re.I):
            continue
        title = line
        if i + 1 < len(lines) and not line.endswith(".") and 2 <= len(lines[i + 1].split()) <= 15 \
                and not re.search(r"\d|,.*,|\band\b.*\band\b", lines[i + 1]) and lines[i + 1][:1].islower():
            title += " " + lines[i + 1]
        return title.rstrip(".")
    return ex.title


_ABBREVIATIONS = {"al", "e.g", "i.e", "eg", "ie", "vs", "fig", "figs", "no", "nos", "dr", "approx", "ca", "cf",
                  "eq", "eqs", "ref", "refs", "vol", "pp", "st", "mr", "ms", "mrs", "prof", "inc", "ltd", "co", "jr",
                  "sr", "resp", "suppl", "tab", "sec", "ch", "est", "etc", "viz", "spp", "sp", "var", "subsp"}
_SENTENCE_END = re.compile(r"[.!?][\"'\u201d\u2019)\]]*\s+")
_LABEL_LINE = re.compile(r"\s*(?:key\s*words?|abbreviations|trial registration|funding)\s*:", re.I)


@lru_cache(maxsize=64)
def _boundaries(text: str) -> tuple[int, ...]:
    """Offsets where a sentence, paragraph or heading line starts.

    PDF text breaks lines after full stops ("cities.\nSevere"), so a full stop followed by any
    whitespace ends a sentence unless the next word is lower-case or the word before it is a common
    abbreviation ("et al.", "Fig.", "vs.") or an initial ("J. Doe"). Section headings and label lines
    such as "Keywords:" are kept out of neighbouring sentences.
    """
    marks = {0, len(text)}
    for m in _SENTENCE_END.finditer(text):
        nxt = text[m.end():m.end() + 1]
        if nxt and nxt.islower():
            continue
        word = re.search(r"([A-Za-z][A-Za-z.]*)$", text[max(0, m.start() - 12):m.start()])
        if word:
            token = word.group(1).rstrip(".").lower()
            if token in _ABBREVIATIONS or (len(token) == 1 and word.group(1)[-1].isupper()):
                continue
        marks.add(m.end())
    for m in re.finditer(r"\n[ \t]*\n", text):
        marks.add(m.end())
    for m in re.finditer(r"[^\n]+", text):
        if _HEADING.match(m.group(0)) or _LABEL_LINE.match(m.group(0)):
            marks.add(m.start())
            marks.add(min(len(text), m.end() + 1))
    return tuple(sorted(marks))


def _sentence_around(text: str, start: int, end: int, limit: int = 320) -> str:
    """The sentence (or sentences) containing text[start:end], whitespace collapsed, at most ~limit chars."""
    marks = _boundaries(text)
    i = bisect_right(marks, start) - 1
    left = marks[i] if i >= 0 else 0
    j = bisect_left(marks, end)
    right = marks[j] if j < len(marks) else len(text)
    raw = text[left:right]
    snippet = re.sub(r"\s+", " ", raw).strip()
    if len(snippet) > limit:
        offset = len(re.sub(r"\s+", " ", text[left:start]).lstrip())
        lo = max(0, min(offset - limit // 3, len(snippet) - limit))
        snippet = ("…" if lo else "") + snippet[lo:lo + limit].strip() + ("…" if lo + limit < len(snippet) else "")
    return snippet


def find_effects(pages: list[str], limit: int = 40) -> list[Effect]:
    out: list[Effect] = []
    seen = set()
    for pno, page in enumerate(pages, 1):
        for m in EFFECT_RE.finditer(page):
            written = re.sub(r"\s+", " ", m.group("measure").strip())
            base = re.sub(r"^(?:[Aa]djusted\s+|a(?=[A-Z]{2}))", "", written)
            kind = MEASURE_NAMES.get(base.lower(), base)
            if base != written:
                kind = "adjusted " + kind
            key = (kind, m.group("est"), m.group("lo"), m.group("hi"))
            if key in seen:
                continue
            seen.add(key)
            out.append(Effect(written, m.group("est"), m.group("lo"), m.group("hi"),
                              _sentence_around(page, m.start(), m.end()), pno, kind=kind))
            if len(out) >= limit:
                return out
    return out


def find_sample_sizes(pages: list[str], limit: int = 8) -> list[Located]:
    out, seen = [], set()
    for pno, page in enumerate(pages, 1):
        for m in N_RE.finditer(page):
            value = (m.group("n1") or m.group("n2") or "").replace(",", "")
            if not value or value in seen or int(value) < 5 or 1900 <= int(value) <= 2100:
                continue
            seen.add(value)
            out.append(Located(_sentence_around(page, m.start(), m.end(), 220), pno))
            if len(out) >= limit:
                return out
    return out


def find_limitations(sections: dict[str, Located], pages: list[str]) -> list[Located]:
    if "limitations" in sections:
        return [Located(sections["limitations"].text[:2500], sections["limitations"].page)]
    out = []
    for pno, page in enumerate(pages, 1):
        for para in re.split(r"\n\s*\n", page):
            if re.search(r"\b(limitations?|strengths and weaknesses|should be interpreted with caution|"
                         r"potential (?:bias|confounding)|residual confounding|selection bias|recall bias|"
                         r"misclassification)\b", para, re.I) and len(para) > 120:
                out.append(Located(re.sub(r"\s+", " ", para).strip()[:1500], pno))
                if len(out) >= 3:
                    return out
    return out


def split_references(text: str, limit: int = 400) -> list[str]:
    entries: list[str] = []
    current: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^(?:\[\d{1,3}\]|\d{1,3}\.)\s+\S", stripped):
            if current:
                entries.append(" ".join(current))
            current = [re.sub(r"^(?:\[\d{1,3}\]|\d{1,3}\.)\s+", "", stripped)]
        elif current:
            current.append(stripped)
        else:
            current = [stripped]
    if current:
        entries.append(" ".join(current))
    if len(entries) <= 1 and text.strip():
        # Unnumbered styles: one reference per line that ends with a year/page pattern.
        entries = [ln.strip() for ln in text.split("\n") if len(ln.strip()) > 40]
    return [re.sub(r"\s+", " ", e)[:600] for e in entries[:limit]]


def own_doi(pages: list[str], sections: dict[str, Located]) -> str | None:
    """The paper's own DOI: printed on its first page, or on the second when the reference list starts later
    (a DOI near the references belongs to a cited work)."""
    refs = sections.get("references")
    candidates = pages[:1]
    if len(pages) > 1 and not (refs and refs.page and refs.page <= 2):
        candidates.append(pages[1])
    for text in candidates:
        if refs and refs.text and refs.page == 1:
            text = text.split(refs.text[:80])[0] if refs.text[:80] in text else text
        m = DOI_RE.search(text)
        if m:
            return m.group(1)
    return None


def analyze(ex: Extracted) -> PaperAnalysis:
    pages = _pages(ex)
    out = PaperAnalysis()
    out.sections = find_sections(pages)
    if "abstract" not in out.sections:
        inline = _inline_abstract(pages)
        if inline:
            out.sections["abstract"] = inline
    head = "\n".join(pages[:2])
    doi = ex.metadata.get("doi") or own_doi(pages, out.sections)
    out.doi = doi.rstrip(".").lower() if doi else None
    km = re.search(r"\bKey ?words?\s*[:\-—]\s*(.+)", head, re.I)
    if km:
        out.keywords = [k.strip() for k in re.split(r"[;,·•]", km.group(1))[:12] if 2 < len(k.strip()) < 60]
    elif ex.metadata.get("keywords"):
        out.keywords = [k.strip() for k in re.split(r"[;,]", str(ex.metadata["keywords"])) if k.strip()][:12]
    out.title = guess_title(ex)
    core = {"abstract", "methods", "results", "discussion", "references"}
    out.is_paper = bool(out.doi) or len(core & set(out.sections)) >= 3
    out.effects = find_effects(pages)
    out.p_values = sum(len(P_RE.findall(p)) for p in pages)
    out.sample_sizes = find_sample_sizes(pages)
    out.limitations = find_limitations(out.sections, pages) if out.is_paper else []
    refs = out.sections.get("references")
    if refs:
        out.references = split_references(refs.text)
        out.reference_dois = list(dict.fromkeys(m.group(1).rstrip(".") for m in DOI_RE.finditer(refs.text)))[:400]
    abstract = out.sections.get("abstract")
    methods = out.sections.get("methods")
    record = SourceRecord(title=out.title or "", provider="document",
                          abstract=(abstract.text if abstract else "")[:3000] + " " + (methods.text if methods else "")[:2000])
    out.design, basis = classify_design(record)
    out.design_basis = basis.replace("title/abstract", "title, abstract and methods of the document")
    return out
