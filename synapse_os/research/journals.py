"""Scientific journals SYNAPSE can watch for new publications, and how a research request names them.

SYNAPSE learns of new articles only from open bibliographic services:

* **Europe PMC**, for journals it indexes. Its records carry abstracts, PubMed ids and publication types (which
  is how a new randomised trial or meta-analysis is recognised).
* **Crossref**, for the others, or when Europe PMC is switched off or unavailable. Every DOI a publisher
  registers is there, but an abstract only when the publisher deposits one, so a Crossref record is kept when all
  the topic's words appear in its title or abstract (see ``matches_topic``).

SYNAPSE never fetches articles from publishers' sites. A subscription article is known by its record and its
abstract, and the notes and reports say so; nothing is presented as read in full when it was not.

Every ISSN below is one that Crossref's own record for the journal lists (api.crossref.org/journals/{issn},
checked 2026-12-10). An ISSN that Crossref did not know was left out rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

GROUPS = ("General science", "Medicine", "Infectious diseases", "Epidemiology and public health",
          "Physical sciences and space")


@dataclass(frozen=True)
class Journal:
    id: str
    name: str
    issns: tuple[str, ...]
    group: str
    field: str
    index: str = "europepmc"  # where new records are looked for: "europepmc" or "crossref"
    aliases: tuple[str, ...] = ()
    # The name is also an ordinary word ("Nature", "Cell"): it counts only when capitalised and placed where a
    # journal goes ("… in Nature", "Nature and Science for …").
    common_word: bool = False
    # The name is also the name of a field ("Epidemiology"): it counts only with the word "journal" or beside
    # another journal ("in AJE and Epidemiology").
    field_name: bool = False

    @property
    def short(self) -> str:
        """The name used in requests and reports: the usual abbreviation where there is one."""
        for alias in self.aliases:
            if alias.isupper() and 2 <= len(alias) <= 6:
                return alias
        return self.name

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "short": self.short, "issns": list(self.issns),
                "group": self.group, "field": self.field, "index": self.index, "aliases": list(self.aliases),
                "index_label": INDEX_LABELS[self.index]}


INDEX_LABELS = {"europepmc": "Europe PMC", "crossref": "Crossref"}

JOURNALS: tuple[Journal, ...] = (
    # General science
    Journal("nature", "Nature", ("0028-0836", "1476-4687"), "General science", "multidisciplinary science",
            common_word=True),
    Journal("science", "Science", ("0036-8075", "1095-9203"), "General science", "multidisciplinary science",
            common_word=True),
    Journal("pnas", "Proceedings of the National Academy of Sciences", ("0027-8424", "1091-6490"),
            "General science", "multidisciplinary science",
            aliases=("PNAS", "Proceedings of the National Academy of Sciences", "Proc Natl Acad Sci USA",
                     "Proc Natl Acad Sci")),
    Journal("cell", "Cell", ("0092-8674",), "General science", "cell and molecular biology", common_word=True),
    # Medicine
    Journal("nejm", "The New England Journal of Medicine", ("0028-4793", "1533-4406"), "Medicine",
            "general medicine",
            aliases=("NEJM", "The New England Journal of Medicine", "New England Journal of Medicine",
                     "N Engl J Med")),
    Journal("lancet", "The Lancet", ("0140-6736", "1474-547X"), "Medicine", "general medicine",
            aliases=("The Lancet", "Lancet"), common_word=True),
    Journal("jama", "JAMA", ("0098-7484", "1538-3598"), "Medicine", "general medicine",
            aliases=("JAMA", "Journal of the American Medical Association")),
    Journal("bmj", "The BMJ", ("0959-8138", "1756-1833"), "Medicine", "general medicine",
            aliases=("BMJ", "The BMJ", "British Medical Journal")),
    Journal("nature-medicine", "Nature Medicine", ("1078-8956", "1546-170X"), "Medicine", "biomedical research",
            aliases=("Nature Medicine", "Nat Med")),
    # Infectious diseases
    Journal("lancet-infectious-diseases", "The Lancet Infectious Diseases", ("1473-3099",), "Infectious diseases",
            "infectious diseases",
            aliases=("The Lancet Infectious Diseases", "Lancet Infectious Diseases", "Lancet Infect Dis")),
    Journal("emerging-infectious-diseases", "Emerging Infectious Diseases", ("1080-6040", "1080-6059"),
            "Infectious diseases", "infectious diseases (CDC)",
            aliases=("Emerging Infectious Diseases", "Emerg Infect Dis")),
    Journal("clinical-infectious-diseases", "Clinical Infectious Diseases", ("1058-4838", "1537-6591"),
            "Infectious diseases", "infectious diseases",
            aliases=("Clinical Infectious Diseases", "Clin Infect Dis")),
    Journal("journal-of-infectious-diseases", "The Journal of Infectious Diseases", ("0022-1899", "1537-6613"),
            "Infectious diseases", "infectious diseases",
            aliases=("The Journal of Infectious Diseases", "Journal of Infectious Diseases", "J Infect Dis")),
    Journal("vaccine", "Vaccine", ("0264-410X",), "Infectious diseases", "vaccinology", common_word=True),
    Journal("plos-ntd", "PLOS Neglected Tropical Diseases", ("1935-2735",), "Infectious diseases",
            "neglected tropical diseases",
            aliases=("PLOS Neglected Tropical Diseases", "PLoS Negl Trop Dis", "PLOS NTDs", "PLOS NTD")),
    Journal("nature-microbiology", "Nature Microbiology", ("2058-5276",), "Infectious diseases", "microbiology",
            aliases=("Nature Microbiology", "Nat Microbiol")),
    # Epidemiology and public health
    Journal("american-journal-of-epidemiology", "American Journal of Epidemiology", ("0002-9262", "1476-6256"),
            "Epidemiology and public health", "epidemiology",
            aliases=("AJE", "American Journal of Epidemiology", "Am J Epidemiol")),
    Journal("epidemiology", "Epidemiology", ("1044-3983", "1531-5487"), "Epidemiology and public health",
            "epidemiology", common_word=True, field_name=True),
    Journal("international-journal-of-epidemiology", "International Journal of Epidemiology",
            ("0300-5771", "1464-3685"), "Epidemiology and public health", "epidemiology",
            aliases=("IJE", "International Journal of Epidemiology", "Int J Epidemiol")),
    Journal("mmwr", "Morbidity and Mortality Weekly Report", ("0149-2195", "1545-861X"),
            "Epidemiology and public health", "public health surveillance (CDC)",
            aliases=("MMWR", "Morbidity and Mortality Weekly Report")),
    Journal("eurosurveillance", "Eurosurveillance", ("1025-496X", "1560-7917"), "Epidemiology and public health",
            "infectious disease surveillance (ECDC)", aliases=("Eurosurveillance", "Euro Surveill")),
    # Physical sciences and space
    # Europe PMC's newest Physical Review Letters record was six weeks old when checked; Crossref was current.
    Journal("physical-review-letters", "Physical Review Letters", ("0031-9007", "1079-7114"),
            "Physical sciences and space", "physics", index="crossref",
            aliases=("PRL", "Physical Review Letters", "Phys Rev Lett")),
    Journal("nature-materials", "Nature Materials", ("1476-1122", "1476-4660"), "Physical sciences and space",
            "materials science", aliases=("Nature Materials", "Nat Mater")),
    Journal("astrobiology", "Astrobiology", ("1531-1074", "1557-8070"), "Physical sciences and space",
            "astrobiology", common_word=True, field_name=True),
)

BY_ID = {j.id: j for j in JOURNALS}


def _names(j: Journal) -> tuple[str, ...]:
    return tuple(dict.fromkeys((j.name, *j.aliases)))


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(".", " ")).strip().lower()


@lru_cache(maxsize=1)
def _lookup() -> dict[str, Journal]:
    out: dict[str, Journal] = {}
    for j in JOURNALS:
        out[j.id] = j
        for name in _names(j):
            out.setdefault(_key(name), j)
    return out


def resolve(name: str) -> Journal | None:
    """A journal by its id, name or abbreviation, ignoring case and dots ("nejm", "N. Engl. J. Med.")."""
    key = _key(name or "")
    key = re.sub(r"^the ", "", key) if key not in _lookup() else key
    return _lookup().get(key) or _lookup().get(f"the {key}")


def require(names: list[str]) -> list[Journal]:
    """Journals for ``names``; raises ValueError naming any that SYNAPSE does not know."""
    found, unknown = [], []
    for name in names:
        j = resolve(name)
        if j is None:
            unknown.append(name)
        elif j not in found:
            found.append(j)
    if unknown:
        raise ValueError(f"SYNAPSE does not know the journal(s) {', '.join(map(repr, unknown))}. It can watch: "
                         + ", ".join(j.short for j in JOURNALS) + ".")
    return found


# ---------------------------------------------------------------------------------------------- reading requests
def _name_pattern(name: str, sensitive: bool) -> str:
    body = r"\.?\s+".join(re.escape(part) for part in name.replace(".", " ").split()) + r"\.?"
    return f"(?:{body})" if sensitive else f"(?i:{body})"


@lru_cache(maxsize=1)
def _patterns() -> dict[str, re.Pattern]:
    names = sorted({(name, j.common_word) for j in JOURNALS for name in _names(j)}, key=lambda x: -len(x[0]))
    name = "(?:" + "|".join(_name_pattern(n, sensitive) for n, sensitive in names) + ")"
    item = rf"(?:(?i:the)\s+)?{name}"
    sep = r"(?:\s*,\s*(?:(?i:and|or)\s+)?|\s+(?i:and|or)\s+|\s*&\s*)"
    names_list = rf"(?<![\w-]){item}(?:{sep}{item})*(?![\w-])"
    journal_word = r"(?:(?i:the)\s+)?(?i:journals?)\s+"
    return {
        "name": re.compile(rf"(?<![\w-]){name}(?![\w-])"),
        # "… in NEJM and The Lancet", "… published in the journal Science"
        "trail": re.compile(rf"^(?P<topic>.*?)[\s,;:]+(?:(?i:as\s+)?(?i:published|appearing)\s+)?(?i:in|from)\s+"
                            rf"(?P<jw>{journal_word})?(?P<list>{names_list})(?P<jw2>\s+(?i:journals?))?\s*$"),
        # "NEJM and JAMA for antimicrobial resistance", "the journal Nature", "NEJM"
        "lead": re.compile(rf"^(?P<jw>{journal_word})?(?P<list>{names_list})(?P<jw2>\s+(?i:journals?))?"
                           rf"(?:\s*[,:]?\s+(?i:for|about|on|regarding|concerning|covering|involving)\s+(?P<topic>.+))?"
                           r"\s*$"),
        # "(journals: NEJM, The Lancet)" added by the forms and the command line
        "suffix": re.compile(r"\s*[(\[]\s*(?i:journals?)\s*:\s*(?P<names>[^)\]]*)[)\]]\s*$"),
    }


def _in_list(text: str) -> list[Journal]:
    out: list[Journal] = []
    for m in _patterns()["name"].finditer(text):
        j = resolve(m.group(0))
        if j is not None and j not in out:
            out.append(j)
    return out


def _accept(found: list[Journal], explicit: bool, slot: bool) -> bool:
    """Whether names read from a request really name journals (see ``Journal.common_word``)."""
    if not found:
        return False
    if explicit or any(not j.common_word for j in found):
        return True
    return slot and not any(j.field_name for j in found)


def take_suffix(request: str) -> tuple[str, list[str]]:
    """Split off a trailing "(journals: A, B)". Returns the rest and the names given (not yet resolved)."""
    m = _patterns()["suffix"].search(request or "")
    if not m:
        return request, []
    names = [n.strip() for n in re.split(r"\s*(?:[,;]|\band\b|&)\s*", m.group("names")) if n.strip()]
    return request[:m.start()].rstrip(), names


def split_names(request: str, lead_end: int = 0) -> tuple[str, list[Journal], str | None]:
    """Find where a request names journals. Returns (request without them, journals, hint).

    ``lead_end`` is where the request's leading verb ends ("Monitor " in "Monitor NEJM for …"). Names are taken
    only from a journal's place in the sentence, so "monitor research in cell biology" names no journal, and
    "monitor CRISPR in Cell" names one. The hint, when not None, explains an ambiguous name that was not taken.
    """
    pats = _patterns()
    m = pats["trail"].match(request)
    if m:
        found = _in_list(m.group("list"))
        if _accept(found, bool(m.group("jw") or m.group("jw2")), slot=True):
            return m.group("topic").rstrip(" ,;:"), found, None
    lead, rest = request[:lead_end], request[lead_end:]
    m = pats["lead"].match(rest)
    if m:
        found = _in_list(m.group("list"))
        explicit = bool(m.group("jw") or m.group("jw2"))
        if _accept(found, explicit, slot=m.group("topic") is not None):
            return (lead + (m.group("topic") or "")).strip(), found, None
    mentioned = [j for j in _in_list(request) if j.common_word]
    if mentioned:
        j = mentioned[0]
        return request, [], (f"If you meant the journal {j.name}, write “the journal {j.name}”, or choose it "
                             "in the list of journals.")
    return request, [], None


def with_journals(request: str, journals: list[Journal]) -> str:
    """``request`` with a "(journals: …)" suffix naming ``journals`` (replacing any suffix it had)."""
    rest, _ = take_suffix(request)
    if not journals:
        return rest
    return f"{rest} (journals: {', '.join(j.short for j in journals)})"


# ---------------------------------------------------------------------------------------------- matching topics
FILLER = {"research", "recent", "new", "latest", "developments", "development", "studies", "study", "publications",
          "publication", "papers", "paper", "articles", "article", "literature", "evidence", "findings", "advances",
          "progress", "update", "updates", "trends", "field", "topic", "involving", "concerning", "about", "on",
          "in", "of", "the", "a", "an", "and", "for", "to", "with", "anything", "everything", "all", "any"}


def topic_terms(topic: str) -> list[str]:
    """The words of a topic that say what it is about (not "recent research on")."""
    return [w for w in re.findall(r"[\w\-']+", topic or "") if w.lower() not in FILLER]


def matches_topic(title: str, abstract: str | None, topic: str) -> bool:
    """Whether a Crossref record is on ``topic``: every word of the topic appears in its title or abstract, in any
    order, a plural ending allowed ("antimicrobial resistance" matches "Resistance to antimicrobials").

    Europe PMC searches a short topic as a phrase; Crossref is matched on all words instead because many of its
    records have a title and no abstract, and a title seldom repeats a topic's exact wording."""
    terms = topic_terms(topic)
    if not terms:
        return True
    text = " ".join(re.findall(r"[\w']+", f"{title or ''} {abstract or ''}".lower()))

    def word(t: str) -> str:
        parts = [re.escape(p) for p in re.findall(r"[\w']+", t.lower())]
        return r"\s*".join(parts) + r"(?:s|es)?"

    return all(re.search(r"\b" + word(t) + r"\b", text) for t in terms)
