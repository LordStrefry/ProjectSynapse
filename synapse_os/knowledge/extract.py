"""Knowledge extraction: what in an exchange is worth keeping, and how it connects.

Two layers:

* **Heuristics (no model needed)** - acronym definitions (Schwartz-Hearst style), RAKE keyphrases,
  binomial organism names, and *entity linking* against names that already exist in the vault.
  Heuristics never invent facts: they only find names and link to notes the user already has.
* **Model extraction (optional)** - a local model (or Claude, if routed there) returns concepts,
  claims, typed relationships and follow-up questions as JSON. Everything it returns is validated by
  ordinary code before it can touch the vault: unknown relationship types, citations to sources that
  were not retrieved, empty or oversized fields and self-references are dropped, and every claim is
  stored as ``ai-generated`` with its provenance.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..schema import EPISTEMIC_CATEGORIES, RELATION_TYPES, resolve_relation
from ..util import STOPWORDS, light_stem, normalize_name, tokenize
from .classifier import valid_domain

# ---------------------------------------------------------------------------------------------- heuristics
_ACRO_RE = re.compile(r"\(([A-Za-z][A-Za-z0-9\-]{1,9})\)")
_BINOMIAL_RE = re.compile(r"\b([A-Z][a-z]{2,}|[A-Z][a-z]?\.)\s([a-z]{3,}(?:i|ae|us|um|is|ensis|iae|a|ans|ens|ii|oides))\b")
_NOT_GENUS = {"The", "This", "That", "These", "Those", "There", "Their", "Such", "Each", "Some", "Many", "Most",
              "When", "While", "Where", "Which", "What", "With", "From", "Into", "Over", "Under", "After", "Before",
              "Both", "Other", "Several", "Fig", "Table", "Our", "Its", "His", "Her", "One", "Two", "Three", "First",
              "Recent", "Previous", "Data", "In", "On", "At", "For", "And", "But", "Also", "However", "Although",
              "Because", "Since", "Here", "Then", "Thus", "Therefore", "Furthermore", "Moreover", "We", "They"}


def find_acronyms(text: str) -> dict[str, str]:
    """``antibody-dependent enhancement (ADE)`` -> {"ADE": "antibody-dependent enhancement"}."""
    found: dict[str, str] = {}
    for m in _ACRO_RE.finditer(text or ""):
        short = m.group(1)
        letters = [c.lower() for c in short if c.isalpha()]
        if not (2 <= len(letters) <= 8) or sum(c.isupper() for c in short) < 2:
            continue
        before = re.findall(r"[A-Za-z0-9][\w'’]*(?:-[\w'’]+)*", text[max(0, m.start() - 160): m.start()])
        if not before:
            continue
        # Walk backwards over words, matching acronym letters against word (and hyphen-part) initials.
        window = before[-(len(letters) + 4):]
        best = None
        for start in range(len(window) - 1, -1, -1):
            candidate = window[start:]
            initials = []
            for word in candidate:
                parts = [p for p in word.split("-") if p]
                initials.extend(p[0].lower() for p in parts)
            joined = "".join(initials)
            if _is_subsequence(letters, joined) and joined[0] == letters[0]:
                best = candidate
                break
        if best and len(best) <= min(len(letters) + 5, len(letters) * 2):
            long_form = " ".join(best)
            if long_form.lower() != short.lower() and len(long_form) >= len(short) + 3:
                found.setdefault(short, long_form)
    return found


def _is_subsequence(needle: list[str], haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def binomial_names(text: str) -> list[str]:
    out = []
    for m in _BINOMIAL_RE.finditer(text or ""):
        genus, species = m.group(1), m.group(2)
        if genus in _NOT_GENUS or species in STOPWORDS:
            continue
        out.append(f"{genus} {species}")
    return list(dict.fromkeys(out))


GENERIC_WORDS = frozenset("""cell cells virus viruses data model models system systems health disease diseases
infection infections study studies protein proteins gene genes analysis method methods risk risks result results theory
life time energy water power history science research question questions project projects note notes idea ideas work
book books paper papers review design process structure function network learning memory growth change test tests
treatment therapy patient patients population sample samples evidence effect effects plan plans goal goals team
person people world body brain food money price rate rates level levels type types group groups case cases""".split())

_PHRASE_SPLIT = re.compile(r"[.,;:!?()\[\]{}\"“”‘’/\\|<>=+*#@%&^~`]|\s-\s|\n")


def keyphrases(text: str, k: int = 12, max_words: int = 4) -> list[tuple[str, float]]:
    """RAKE (Rose et al. 2010): candidate phrases are runs of non-stopwords; score = sum of word degree/frequency."""
    candidates: list[list[str]] = []
    for fragment in _PHRASE_SPLIT.split(text or ""):
        words = re.findall(r"[A-Za-z][A-Za-z0-9'’\-]*", fragment)
        run: list[str] = []
        for word in words:
            if word.lower() in STOPWORDS or len(word) < 2:
                if run:
                    candidates.append(run)
                run = []
            else:
                run.append(word)
        if run:
            candidates.append(run)
    candidates = [c for c in candidates if 1 <= len(c) <= max_words]
    freq: Counter = Counter()
    degree: Counter = Counter()
    for phrase in candidates:
        for word in phrase:
            lw = word.lower()
            freq[lw] += 1
            degree[lw] += len(phrase)
    scores: dict[str, float] = {}
    surface: dict[str, str] = {}
    counts: Counter = Counter()
    for phrase in candidates:
        key = " ".join(light_stem(w.lower()) for w in phrase)
        score = sum(degree[w.lower()] / freq[w.lower()] for w in phrase)
        counts[key] += 1
        if key not in scores or score > scores[key]:
            scores[key] = score
            surface[key] = " ".join(phrase)
    ranked = sorted(scores, key=lambda key: -(scores[key] * (1 + 0.5 * (counts[key] - 1))))
    out = []
    for key in ranked:
        phrase = surface[key]
        if len(phrase) < 4 or phrase.isdigit():
            continue
        out.append((phrase, round(scores[key] * (1 + 0.5 * (counts[key] - 1)), 3)))
        if len(out) >= k:
            break
    return out


def link_existing_notes(db, text: str, *, exclude: set[str] | None = None, limit: int = 25,
                        types: tuple[str, ...] = ("concept", "entity", "procedure", "note", "hypothesis", "question",
                                                  "project", "course", "moc")) -> list[dict]:
    """Find notes whose title or alias appears verbatim (case-insensitive) in ``text``.

    This is the safe, model-free way to connect a conversation to existing knowledge: it can only
    point at notes the user already has, and it records *mentions*, never typed relationships.
    """
    words = re.findall(r"[A-Za-z0-9][\w'’\-]*", text or "")
    grams: set[str] = set()
    capitalised: set[str] = set()  # single words written with a capital (names, acronyms), not sentence-initial
    for i, word in enumerate(words):
        if (word.isupper() and len(word) >= 2) or (word[0].isupper() and i > 0 and not re.search(
                r"[.!?:]\s*$", (text or "")[: (text or "").find(word)] or ".")):
            capitalised.add(normalize_name(word))
    for n in range(1, 6):
        for i in range(0, max(0, len(words) - n + 1)):
            gram = " ".join(words[i:i + n])
            if n == 1 and (gram.lower() in STOPWORDS or len(gram) < 3):
                continue
            grams.add(normalize_name(gram))
    if not grams:
        return []
    found: dict[str, dict] = {}
    grams_list = sorted(grams)
    placeholders_types = ",".join("?" * len(types))
    for i in range(0, len(grams_list), 400):
        chunk = grams_list[i:i + 400]
        rows = db.query(
            f"SELECT nn.name, nn.kind, n.id, n.title, n.type, n.path FROM note_names nn JOIN notes n ON n.id = nn.note_id "
            f"WHERE nn.name IN ({','.join('?' * len(chunk))}) AND n.type IN ({placeholders_types})",
            (*chunk, *types))
        for row in rows:
            if exclude and row["id"] in exclude:
                continue
            name = row["name"]
            # A single generic word ("cell", "data", "model") is not a meaningful link unless written as a name.
            if " " not in name and (len(name) < 4 or name in STOPWORDS or
                                    (name in GENERIC_WORDS and name not in capitalised)):
                continue
            prev = found.get(row["id"])
            if prev is None or len(name) > len(prev["matched"]):
                found[row["id"]] = {"id": row["id"], "title": row["title"], "type": row["type"], "path": row["path"],
                                    "matched": name, "kind": row["kind"]}
    ranked = sorted(found.values(), key=lambda item: -len(item["matched"]))
    return ranked[:limit]


# ---------------------------------------------------------------------------------------------- model extraction
@dataclass
class ConceptSpec:
    name: str
    type: str = "concept"
    aliases: list[str] = field(default_factory=list)
    domain: str | None = None
    summary: str = ""
    central: bool = False


@dataclass
class ClaimSpec:
    concept: str
    text: str
    sources: list[int] = field(default_factory=list)
    confidence: float | None = None
    epistemic: str | None = None


@dataclass
class RelationSpec:
    source: str
    relation: str
    target: str
    sources: list[int] = field(default_factory=list)
    confidence: float | None = None


@dataclass
class Extraction:
    title: str = ""
    summary: str = ""
    conclusions: list[str] = field(default_factory=list)
    concepts: list[ConceptSpec] = field(default_factory=list)
    claims: list[ClaimSpec] = field(default_factory=list)
    relations: list[RelationSpec] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    method: str = "heuristic"
    provider_label: str = ""
    dropped: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        from dataclasses import asdict

        return asdict(self)


EXTRACTION_SYSTEM = (
    "You maintain a careful personal knowledge base. From the exchange you are given, extract only durable "
    "knowledge worth remembering for years: a few central concepts, factual claims, typed relationships between "
    "concepts, and good follow-up research questions. Never add facts that are not in the answer or the numbered "
    "sources. Cite source numbers only when that source states the claim. Use 'associated_with' for statistical "
    "associations and reserve causal relationships (causes, prevents, inhibits, ...) for mechanisms the sources "
    "establish. Reply with JSON only."
)

EXTRACTION_SHAPE = """{
  "title": "short title for this exchange (max 8 words)",
  "summary": "one or two sentences: what was asked and concluded",
  "conclusions": ["key conclusion", "..."],
  "concepts": [{"name": "Canonical Name", "type": "concept|entity|procedure", "aliases": ["abbreviation"],
                "domain": "domain-key", "summary": "1-2 sentence definition", "central": true}],
  "claims": [{"concept": "Canonical Name", "text": "self-contained factual statement", "sources": [1],
              "confidence": 0.8, "epistemic": "established|strong-evidence|preliminary|disputed|hypothesis|speculation"}],
  "relations": [{"source": "Concept A", "relation": "relation_key", "target": "Concept B", "sources": [1],
                 "confidence": 0.7}],
  "questions": ["follow-up research question?"]
}"""

_BAD_NAME = re.compile(r"[\[\]|#^\n\r\t<>{}]|::")
_MAX = {"concepts": 6, "claims": 14, "relations": 12, "questions": 5, "conclusions": 4}


def _clean_name(value) -> str | None:
    if not isinstance(value, str):
        return None
    name = re.sub(r"\s+", " ", value).strip().strip(".,;:")
    if not (2 <= len(name) <= 80) or _BAD_NAME.search(name):
        return None
    if name.lower() in STOPWORDS:
        return None
    return name


def _clean_text(value, lo: int, hi: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) < lo:
        return None
    if len(text) > hi:
        text = text[:hi].rsplit(" ", 1)[0] + "…"
    return text


def _confidence(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v > 1.0 and v <= 100:
        v = v / 100.0
    return round(min(max(v, 0.0), 1.0), 2)


def _source_numbers(value, valid: set[int]) -> list[int]:
    out = []
    for item in value if isinstance(value, list) else [value]:
        try:
            n = int(str(item).strip().strip("[]"))
        except (TypeError, ValueError):
            continue
        if n in valid and n not in out:
            out.append(n)
    return out


def validate_extraction(data, *, valid_sources: set[int], known_names: set[str] | None = None) -> Extraction:
    """Turn untrusted model JSON into a safe :class:`Extraction` (pure function, fully testable)."""
    ex = Extraction(method="model")
    if not isinstance(data, dict):
        ex.dropped.append("reply was not a JSON object")
        return ex
    ex.title = _clean_text(data.get("title"), 3, 90) or ""
    ex.title = re.sub(r"[\[\]|#^]", "", ex.title)
    ex.summary = _clean_text(data.get("summary"), 10, 600) or ""
    ex.conclusions = [c for c in (_clean_text(x, 10, 400) for x in (data.get("conclusions") or [])[:_MAX["conclusions"]]) if c]

    concepts: dict[str, ConceptSpec] = {}
    for item in (data.get("concepts") or [])[: _MAX["concepts"] * 2]:
        if not isinstance(item, dict):
            continue
        name = _clean_name(item.get("name"))
        if not name:
            ex.dropped.append(f"concept with invalid name: {str(item.get('name'))[:60]}")
            continue
        key = normalize_name(name)
        if key in concepts:
            continue
        ctype = str(item.get("type") or "concept").lower()
        if ctype not in ("concept", "entity", "procedure"):
            ctype = "concept"
        aliases = []
        for alias in (item.get("aliases") or [])[:5]:
            alias = _clean_name(alias)
            if alias and normalize_name(alias) != key:
                aliases.append(alias)
        concepts[key] = ConceptSpec(
            name=name, type=ctype, aliases=aliases, domain=valid_domain(item.get("domain")),
            summary=_clean_text(item.get("summary"), 10, 500) or "", central=bool(item.get("central")))
        if len(concepts) >= _MAX["concepts"]:
            break
    ex.concepts = list(concepts.values())
    names = set(concepts) | {normalize_name(n) for n in (known_names or set())}
    for c in ex.concepts:
        names.update(normalize_name(a) for a in c.aliases)

    for item in (data.get("claims") or [])[: _MAX["claims"] * 2]:
        if not isinstance(item, dict):
            continue
        concept = _clean_name(item.get("concept"))
        text = _clean_text(item.get("text"), 15, 400)
        if not concept or not text:
            ex.dropped.append("claim without concept or text")
            continue
        if normalize_name(concept) not in names:
            ex.dropped.append(f"claim about unknown concept '{concept}'")
            continue
        epistemic = str(item.get("epistemic") or "").lower().strip() or None
        if epistemic not in EPISTEMIC_CATEGORIES:
            epistemic = None
        cited = _source_numbers(item.get("sources") or [], valid_sources)
        if item.get("sources") and not cited:
            ex.dropped.append(f"citation(s) {item.get('sources')} removed from a claim: no such retrieved source")
        ex.claims.append(ClaimSpec(concept, text, cited, _confidence(item.get("confidence")), epistemic))
        if len(ex.claims) >= _MAX["claims"]:
            break

    seen_rel = set()
    for item in (data.get("relations") or [])[: _MAX["relations"] * 2]:
        if not isinstance(item, dict):
            continue
        src, dst = _clean_name(item.get("source")), _clean_name(item.get("target"))
        rel, flipped = resolve_relation(str(item.get("relation") or ""))
        if flipped:  # "A caused_by B" is recorded as "B causes A"
            src, dst = dst, src
        if not src or not dst or normalize_name(src) == normalize_name(dst):
            ex.dropped.append("relation with missing or identical endpoints")
            continue
        if rel not in RELATION_TYPES or rel in ("links_to", "mentions", "same_as"):
            ex.dropped.append(f"relation type '{item.get('relation')}' is not allowed")
            continue
        if normalize_name(src) not in names or normalize_name(dst) not in names:
            ex.dropped.append(f"relation {src} -{rel}-> {dst} refers to an unknown concept")
            continue
        key = (normalize_name(src), rel, normalize_name(dst))
        if key in seen_rel:
            continue
        seen_rel.add(key)
        ex.relations.append(RelationSpec(src, rel, dst, _source_numbers(item.get("sources") or [], valid_sources),
                                         _confidence(item.get("confidence"))))
        if len(ex.relations) >= _MAX["relations"]:
            break

    for q in (data.get("questions") or [])[: _MAX["questions"] * 2]:
        q = _clean_text(q, 10, 220)
        if q:
            ex.questions.append(q if q.endswith("?") else q + "?")
        if len(ex.questions) >= _MAX["questions"]:
            break
    return ex


def model_extract(router, *, question: str, answer: str, sources: list[dict], known_names: list[str],
                  privacy: str, allow_external: bool, preferred: str | None = None,
                  tier: str = "light") -> Extraction | None:
    """Run structured extraction on the light tier. Returns None when no model can do it."""
    from ..ai import AIRequest, ProviderError
    from ..sentinel import UNTRUSTED_RULE, wrap_untrusted

    listing = []
    for item in sources:
        listing.append(wrap_untrusted(f"[{item['n']}] {item['citation']}\n{(item.get('abstract') or '')[:700]}",
                                      f"source {item['n']}"))
    prompt = (
        f"QUESTION:\n{question}\n\nANSWER:\n{answer[:7000]}\n\nNUMBERED SOURCES:\n" + ("\n".join(listing) or "(none)") +
        f"\n\nEXISTING NOTE NAMES YOU MAY LINK TO: {', '.join(known_names[:40]) or '(none)'}\n"
        f"ALLOWED RELATION KEYS: {', '.join(sorted(k for k in RELATION_TYPES if k not in ('links_to', 'mentions', 'same_as')))}\n"
        f"Return JSON shaped like:\n{EXTRACTION_SHAPE}"
    )
    req = AIRequest.simple("extract", prompt, system=EXTRACTION_SYSTEM + " " + UNTRUSTED_RULE, tier=tier,
                           json_mode=True, max_tokens=1800, privacy=privacy, allow_external=allow_external,
                           preferred=preferred, purpose="knowledge extraction")
    try:
        result = router.complete(req)
    except ProviderError:
        return None
    if result.provider == "extractive":
        return None
    ex = validate_extraction(result.data, valid_sources={s["n"] for s in sources},
                             known_names=set(known_names))
    ex.method = f"model:{result.provider}"
    ex.provider_label = result.provider_label + (f" · {result.model}" if result.model else "")
    return ex


def heuristic_extract(question: str, answer: str) -> Extraction:
    """Model-free fallback: a title and a summary, plus candidate concepts for the gap list (no claims)."""
    terms = [t for t in re.findall(r"[A-Za-z0-9][\w\-]*", question) if t.lower() not in STOPWORDS]
    title = " ".join(terms[:8]) or "Conversation"
    ex = Extraction(title=title[:90], method="heuristic")
    first = re.sub(r"\s+", " ", re.sub(r"[*_>#`]", "", answer or "")).strip()
    ex.summary = (f"Asked: {question.strip()[:200]}" + (f" — {first[:240]}" if first else ""))
    return ex


def support_score(claim: str, source_texts: list[str]) -> float:
    """Share of a claim's content words that appear in the cited sources' titles/abstracts (0..1).

    This is a *relevance* check, not verification: it catches citations to sources that do not even
    discuss the claim's subject. A high score does not prove the source supports the claim.
    """
    terms = {light_stem(t) for t in tokenize(claim)}
    if not terms:
        return 0.0
    best = 0.0
    for text in source_texts:
        words = {light_stem(t) for t in tokenize(text or "")}
        if words:
            best = max(best, len(terms & words) / len(terms))
    return round(best, 2)
