"""Claim-level verification: does the accessible text of a source support one specific claim?

For a claim and the text of a source, SYNAPSE finds the passage that best matches the claim and decides:

``supports``
    The passage states the claim: its key terms are there, every number in the claim is reported, the direction
    and polarity agree, and the source does not merely speculate.
``partial``
    The passage discusses the claim but does not clearly state it: weaker overlap, a number the source does not
    report, or a finding the source states only tentatively.
``contradicts``
    The passage states the opposite (a negated finding, or the opposite direction of effect). Found without a
    model this is only a *possible* contradiction, and it always goes to review.
``not-addressed``
    The text was read and does not discuss the claim.
``unverifiable``
    There is no accessible text to check: title only, nothing retrieved, paywalled or offline.

The basis says what was read: ``abstract``, ``full-text`` (with the section), ``document`` (an ingested file,
with the page) or ``title``. Abstract-level verdicts are labelled as such wherever they are shown.

The quote is always copied by SYNAPSE from the source text. When a model refines a verdict it may only point at
numbered passages SYNAPSE gave it, and the deterministic checks still apply: a number the source does not report
can never be "supported", whatever the model says.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field

from ..util import STOPWORDS, iso, light_stem, split_sentences, truncate

log = logging.getLogger(__name__)

VERDICTS = {
    "supports": "The source states this",
    "partial": "The source discusses this but does not clearly state it",
    "contradicts": "The source states the opposite",
    "not-addressed": "The source does not discuss this",
    "unverifiable": "No accessible text to check",
}
BASIS_LABELS = {"abstract": "abstract", "full-text": "full text", "document": "document", "title": "title only",
                "user": "checked by you"}
METHOD_TEXT = "text-match"

# Words that occur in almost every abstract: they count for little when matching a claim.
_GENERIC = frozenset("""
study studies studied result results show shows showed shown found find finding findings data analysis analyses
analyzed analysed evidence report reported reports reporting observed observe use used uses using based compared
compare comparison level levels patient patients participant participants group groups case cases significant
significantly overall total among including include included method methods approach role important however
present presented provide provided examine examined investigate investigated assess assessed evaluate evaluated
conclusion conclusions background objective objectives aim aims purpose here
""".split())

_UP = frozenset("""increase increased increases increasing raise raised raises rise rose rising greater higher elevated
elevate elevates enhance enhanced enhances promote promoted promotes worsen worsened worsens exacerbate exacerbated
exacerbates amplify amplified amplifies upregulate upregulated upregulates boost boosted boosts accelerate accelerated
accelerates""".split())
_DOWN = frozenset("""less decrease decreased decreases decreasing reduce reduced reduces reducing reduction reductions lower
lowered lowers fewer suppress suppressed suppresses attenuate attenuated attenuates diminish diminished diminishes
decline declined declines mitigate mitigated mitigates prevent prevented prevents protect protected protective protects
downregulate downregulated downregulates inhibit inhibited inhibits slowed""".split())

_NEGATION = re.compile(
    r"\b(?:no|not|never|none|neither|nor|without|cannot|fail(?:ed|s|ing)? to|lack(?:ed|s|ing)? of|absence of|"
    r"unrelated to|unaffected)\b|n't\b", re.I)
_NOT_NEGATION = re.compile(r"\bnot only\b|\bno doubt\b|\bnonetheless\b|\bnone the less\b|\bwithout exception\b|"
                           r"\bnot uncommon\b|\bnot least\b", re.I)
_NULL_RESULT = re.compile(
    r"\bno (?:statistically )?significant\b|\bnot (?:statistically )?significant(?:ly)?\b|"
    r"\bno (?:clear |consistent |measurable |detectable )?(?:evidence|association|difference|effect|benefit|"
    r"reduction|increase|change|impact)\b|\bdid not (?:differ|reduce|increase|improve|change|affect|alter|lower|"
    r"prevent|protect)\b|\b(?:was|were|is|are) not (?:associated|linked|related|correlated)\b", re.I)
_HEDGE = re.compile(
    r"\b(?:may|might|could|possibl[ey]|potential(?:ly)?|suggest(?:s|ed|ing)?|hypothes[ie][sz](?:e|es|ed|ing)?|"
    r"appears? to|appeared to|seems? to|(?:is|are) thought to|putative(?:ly)?|speculat\w*|preliminary|unclear|"
    r"uncertain|plausibl[ey]|presumabl[ey])\b", re.I)

_BOILERPLATE_NUMBERS = re.compile(r"\b9[059]\s?%\s*(?:CI|confidence interval|credible interval|CrI|UI)\b", re.I)
_CITATION_MARKS = re.compile(r"\[\^?[\w,\s–-]{1,20}\]|\[N?\d+(?:[,–-]\s*N?\d+)*\]")
_NUMBER = re.compile(r"(?<![\w.,/])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(\s?%|\s?percent\b)?", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9À-ɏͰ-Ͽ][A-Za-z0-9À-ɏͰ-Ͽ'’]*")
_ABSTRACT_LABEL = re.compile(r"(?:(?<=^)|(?<=[.!?]\s))([A-Z][A-Z /&,-]{2,40}):\s+")

# Short words that still carry meaning in a claim (most short tokens are noise).
_SHORT_KEEP = frozenset({"hiv", "tb", "dna", "rna", "ade", "ifn", "il", "tnf", "igg", "igm", "t", "b", "cd4", "cd8"})


@dataclass
class EvidenceText:
    """The accessible text of one source."""

    source_id: str
    title: str = ""
    segments: list[tuple[str, str]] = field(default_factory=list)  # (location, text)
    basis: str = "abstract"  # abstract | full-text | document | title
    design: str | None = None
    year: int | None = None
    retracted: bool = False
    peer_reviewed: bool | None = None
    first_author: str | None = None
    link: str | None = None  # wikilink to the source note, used when evidence is written to the vault

    @classmethod
    def from_abstract(cls, source_id: str, title: str, abstract: str | None, **kw) -> "EvidenceText":
        segments = segment_abstract(abstract or "")
        return cls(source_id, title or "", segments, basis="abstract" if segments else "title", **kw)

    @property
    def has_text(self) -> bool:
        return any(text.strip() for _loc, text in self.segments)


@dataclass
class EvidenceRecord:
    """One source's verdict on one claim, with the passage it rests on."""

    source_id: str
    verdict: str
    basis: str
    location: str | None = None
    quote: str | None = None
    score: float = 0.0
    method: str = METHOD_TEXT
    reasons: list[str] = field(default_factory=list)
    needs_review: bool = False
    checked: str = ""
    design: str | None = None
    year: int | None = None
    retracted: bool = False
    peer_reviewed: bool | None = None
    first_author: str | None = None
    link: str | None = None
    by: str = "synapse"  # "user" when you wrote or changed the evidence line yourself
    line: str | None = None  # the evidence line as it stands in the note, when the record was read from one

    @property
    def confirmed(self) -> bool:
        """A verdict a person or a model made, not only the text-matching heuristics."""
        return self.by == "user" or self.method.startswith("model:")

    def as_dict(self) -> dict:
        out = asdict(self)
        out.pop("line", None)
        out["verdict_label"] = VERDICTS.get(self.verdict, self.verdict)
        out["basis_label"] = BASIS_LABELS.get(self.basis, self.basis)
        out["confirmed"] = self.confirmed
        return out


@dataclass
class _Window:
    location: str
    text: str
    coverage: float          # weighted share of the claim's terms found in this passage (0..1)
    matched: set[str]
    numbers_ok: bool
    missing_numbers: list[str]
    other_numbers: list[str]
    rank: float = 0.0        # ordering only: coverage, a bonus for stating the claim's numbers, a pair penalty


# ---------------------------------------------------------------------------------------------- text helpers

def basis_of(location: str | None, default: str) -> str:
    """What kind of text a passage came from, from its location label ("full text: Results", "abstract: Methods")."""
    loc = (location or "").lower()
    for prefix, basis in (("full text", "full-text"), ("abstract", "abstract"), ("document", "document"),
                          ("page", "document")):
        if loc.startswith(prefix):
            return basis
    return default


def segment_abstract(text: str) -> list[tuple[str, str]]:
    """Split a structured abstract ("BACKGROUND: ... RESULTS: ...") into labelled parts."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    parts = _ABSTRACT_LABEL.split(text)
    if len(parts) < 3:
        return [("abstract", text)]
    out: list[tuple[str, str]] = []
    if parts[0].strip():
        out.append(("abstract", parts[0].strip()))
    for i in range(1, len(parts) - 1, 2):
        label, body = parts[i].strip().title(), parts[i + 1].strip()
        if body:
            out.append((f"abstract: {label}", body))
    return out


_SUFFIXES = ("izations", "ization", "isations", "isation", "ational", "ations", "ation", "ingly", "edly", "ings",
             "ing", "ments", "ment", "ness", "ions", "ion", "ed", "ive", "ly", "es", "e", "al")


def _norm(token: str) -> str:
    """A matching key for a word: British spellings folded, plurals and common suffixes removed."""
    t = token.lower().strip("'’")
    t = t.replace("haem", "hem").replace("anaem", "anem").replace("oedem", "edem").replace("foet", "fet")
    if t.endswith("our") and len(t) > 5:
        t = t[:-3] + "or"
    t = light_stem(t)
    if t.isdigit() or len(t) <= 4:
        return t
    for suffix in _SUFFIXES:
        if t.endswith(suffix) and len(t) - len(suffix) >= 4:
            return t[: -len(suffix)]
    return t


def _same(a: str, b: str) -> bool:
    """Two matching keys name the same word: equal, or sharing all but one letter of the shorter key
    ("reduc"/"reduct", "transmi"/"transmiss"), with at least five letters in common."""
    if a == b:
        return True
    short = min(len(a), len(b))
    need = max(5, short - 1)
    return short >= 5 and a[:need] == b[:need]


def _present(term: str, words: set[str], index: dict[str, list[str]]) -> bool:
    if term in words:
        return True
    return any(_same(term, w) for w in index.get(term[:4], ()))


def _index(words: set[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for w in words:
        out.setdefault(w[:4], []).append(w)
    return out


def _words(text: str) -> list[str]:
    """Lower-cased word tokens; hyphenated words count as their parts, so "antibody-dependent" matches either way."""
    out = []
    for m in _TOKEN.finditer((text or "").replace("-", " ").replace("‐", " ")):
        out.append(m.group(0))
    return out


def _claim_terms(claim: str) -> dict[str, float]:
    """Weighted content terms of a claim (matching key -> weight)."""
    weights: dict[str, float] = {}
    for raw in _words(_CITATION_MARKS.sub(" ", claim)):
        low = raw.lower()
        if low.replace(".", "").isdigit():
            continue  # numbers are checked separately, by value
        if low in STOPWORDS or (len(low) < 3 and low not in _SHORT_KEEP):
            continue
        stem = _norm(raw)
        if (raw.isupper() and 2 <= len(raw) <= 6) or (raw[0].islower() and any(c.isupper() for c in raw[1:])):
            weight = 1.6  # acronyms (ADE, HIV) and mixed-case names (wMel, mRNA) are specific
        elif low in _GENERIC:
            weight = 0.35
        elif len(low) >= 8:
            weight = 1.3
        else:
            weight = 1.0
        weights[stem] = max(weights.get(stem, 0.0), weight)
    return weights


_COMMON_STARTERS = frozenset("""
the this these those that there here our we its secondary primary higher lower high low increased decreased reduced
early late most many several some both all each patients people children adults women men infants studies research
evidence treatment treatments infection infections vaccination vaccine vaccines exposure exposures risk rate rates
mortality incidence prevalence severe mild acute chronic recent new older younger current previous
""".split())


_LATIN_ENDING = re.compile(r"(?:us|um|ae|ii|is|ensis|oides|i|a)$")
_NOT_LATIN = frozenset("virus viruses status focus versus plus campus census stimulus consensus apparatus corpus nucleus "
                       "bonus thus via data media area idea formula vaccinia mania".split())


def _entities(claim: str) -> dict[str, str]:
    """Names in a claim that a source must mention to be about it: acronyms (ADE), mixed case (wMel, mRNA),
    words with digits (CD4, H1N1), capitalised words (Aedes, Zika) and species epithets (Aedes *albopictus*).
    Returns matching key -> word."""
    out: dict[str, str] = {}
    words = _words(_CITATION_MARKS.sub(" ", claim))
    for prev, w in zip(words, words[1:]):
        if (prev[:1].isupper() and prev[1:].islower() and len(prev) >= 4 and w.islower() and len(w) >= 4
                and _LATIN_ENDING.search(w) and w not in _NOT_LATIN and w not in STOPWORDS and w not in _GENERIC):
            out[_norm(w)] = w
    for i, w in enumerate(words):
        if w.isdigit() or len(w) < 2:
            continue
        low = w.lower()
        named = (
            (any(ch.isdigit() for ch in w) and any(ch.isalpha() for ch in w))
            or (w.isupper() and 2 <= len(w) <= 6)
            or (w[0].islower() and any(ch.isupper() for ch in w[1:]))
            or (w[0].isupper() and len(w) >= 3 and (i > 0 or low not in _COMMON_STARTERS)
                and low not in STOPWORDS and low not in _GENERIC)
        )
        if named:
            out[_norm(w)] = w
    return out


_FINDINGS = re.compile(r"result|finding|conclusion|interpretation|discussion|outcome", re.I)
_CONTEXT = re.compile(r"background|introduction|objective|aim|purpose|rationale|importance", re.I)


def _location_prior(location: str) -> float:
    """Results and conclusions report what a study found; background sections report what was known before."""
    last = location.split(" and ")[-1]
    if _FINDINGS.search(last):
        return 0.04
    if _CONTEXT.search(location) and not _FINDINGS.search(location):
        return -0.04
    return 0.0


def _claim_names(claim: str) -> dict[str, str]:
    """Matching key -> the word as written in the claim (for messages)."""
    out: dict[str, str] = {}
    for raw in _words(_CITATION_MARKS.sub(" ", claim)):
        out.setdefault(_norm(raw), raw)
    return out


def _numbers(text: str) -> list[tuple[float, int, bool, str]]:
    """(value, decimals, is_percent, original) for every number, ignoring "95% CI" and citation marks."""
    text = _BOILERPLATE_NUMBERS.sub(" ", _CITATION_MARKS.sub(" ", text or ""))
    out = []
    for m in _NUMBER.finditer(text):
        raw = m.group(1)
        clean = raw.replace(",", "")
        try:
            value = float(clean)
        except ValueError:
            continue
        decimals = len(clean.split(".")[1]) if "." in clean else 0
        out.append((value, decimals, bool(m.group(2)), m.group(0).strip()))
    return out


def _number_matches(claim_num: tuple[float, int, bool, str], found: list[tuple[float, int, bool, str]],
                    year: int | None) -> bool:
    value, decimals, pct, _raw = claim_num
    if not pct and decimals == 0 and 1900 <= value <= 2099 and year and int(value) == year:
        return True  # "a 2021 trial": the year is the source's publication year
    for f_value, _f_dec, f_pct, _f_raw in found:
        if pct and not f_pct:
            continue
        if f_value == value or round(f_value, decimals) == value:
            return True
    return False


_CLAUSE_END = re.compile(r"[;:.!?]|\b(?:but|whereas|while|although|though|however)\b", re.I)
_DIRECTION_KEYS = None


def _clause_after(text: str, start: int, words: int = 6) -> set[str]:
    """Matching keys of the next few words after ``start``, stopping at the end of the clause."""
    rest = text[start:]
    end = _CLAUSE_END.search(rest)
    if end:
        rest = rest[: end.start()]
    return {_norm(w) for w in _words(rest)[:words]}


def _negated(text: str, anchors: set[str]) -> bool:
    """Is a finding negated? The negation must govern a claim term or a direction word in the same clause."""
    global _DIRECTION_KEYS
    if _DIRECTION_KEYS is None:
        _DIRECTION_KEYS = {_norm(w) for w in _UP | _DOWN}
    lowered = _NOT_NEGATION.sub(" ", text)
    targets = anchors | _DIRECTION_KEYS
    index = _index(targets)
    for pattern, span in ((_NULL_RESULT, 8), (_NEGATION, 5)):
        for m in pattern.finditer(lowered):
            following = _clause_after(lowered, m.end() if pattern is _NEGATION else m.start(), span)
            if any(_present(w, targets, index) for w in following):
                return True
    return False


def _directions(text: str, shared: set[str]) -> set[str]:
    out = set()
    for w in _words(text):
        low = w.lower()
        if _norm(low) in shared:
            continue  # a direction word that is part of a shared name (antibody-dependent *enhancement*)
        if low in _UP:
            out.add("up")
        elif low in _DOWN:
            out.add("down")
    return out


class ClaimVerifier:
    """Deterministic claim verification, optionally refined by a language model."""

    SUPPORT_THRESHOLD = 0.66
    ADDRESSED_THRESHOLD = 0.34
    CONTRADICTION_THRESHOLD = 0.5

    def __init__(self, router=None):
        self.router = router

    # ------------------------------------------------------------------ public
    def verify(self, claim: str, evidence: EvidenceText, *, privacy: str = "personal", allow_external: bool = True,
               use_model: bool = True) -> EvidenceRecord:
        record = self.check(claim, evidence)
        if use_model and self.router is not None and record.verdict not in ("unverifiable", "not-addressed"):
            refined = self._refine_with_model(claim, evidence, record, privacy=privacy, allow_external=allow_external)
            if refined is not None:
                record = refined
        return record

    def check(self, claim: str, evidence: EvidenceText) -> EvidenceRecord:
        """The deterministic verdict (no model)."""
        base = self._base(evidence)
        if not evidence.has_text:
            return EvidenceRecord(**base, verdict="unverifiable",
                                  reasons=["only the title is available, so the claim could not be checked"
                                           if evidence.title else "no text from this source was available"])
        windows = self._windows(claim, evidence)
        if not windows:
            return EvidenceRecord(**base, verdict="not-addressed", reasons=["the source text does not discuss this"])
        best = windows[0]
        weights = _claim_terms(claim)
        quote = self._quote(best.text, best.matched)
        rec = EvidenceRecord(**{**base, "basis": basis_of(best.location, evidence.basis)}, verdict="partial",
                             location=best.location, quote=quote, score=round(best.coverage, 2))
        if best.coverage < self.ADDRESSED_THRESHOLD:
            rec.verdict, rec.quote = "not-addressed", None
            rec.reasons.append("the source text does not discuss this")
            return rec
        doc_words = {_norm(w) for w in _words(evidence.title + " " + " ".join(t for _l, t in evidence.segments))}
        doc_index = _index(doc_words)
        entities = _entities(claim)
        absent = [name for key, name in entities.items() if not _present(key, doc_words, doc_index)]
        if entities and len(absent) == len(entities):
            rec.verdict, rec.quote = "not-addressed", None
            rec.reasons.append("the source does not mention " + ", ".join(absent[:3]))
            return rec
        names = _claim_names(claim)
        # Specific words (long nouns and adjectives such as "thrombocytopenia") must appear somewhere in the source;
        # verbs and adverbs ("carrying", "significantly") are often paraphrased, so they do not count here.
        absent += [names.get(t, t) for t, w in weights.items()
                   if w >= 1.3 and t not in entities and not names.get(t, t).lower().endswith(("ing", "ly", "ed"))
                   and not _present(t, doc_words, doc_index)]
        missing = list(dict.fromkeys(absent))
        anchors = {t for t in best.matched if weights.get(t, 0) >= 1.0}
        claim_neg, window_neg = _negated(claim, anchors), _negated(best.text, anchors)
        shared = {_norm(w) for w in _words(claim)} & {_norm(w) for w in _words(best.text)}
        c_dir, w_dir = _directions(claim, shared), _directions(best.text, shared)
        direction_conflict = (len(c_dir) == 1 and not (c_dir & w_dir) and bool(w_dir - c_dir))
        if claim_neg != window_neg and best.coverage >= self.CONTRADICTION_THRESHOLD:
            rec.verdict, rec.needs_review = "contradicts", True
            rec.reasons.append("the source reports this finding as absent or negative" if window_neg else
                               "the claim says this does not happen, but the source reports that it does")
            return rec
        if direction_conflict and not claim_neg and not window_neg and best.coverage >= self.CONTRADICTION_THRESHOLD:
            rec.verdict, rec.needs_review = "contradicts", True
            word = {"up": "an increase", "down": "a decrease"}
            rec.reasons.append(f"the claim states {word[next(iter(c_dir))]}, the source reports "
                               f"{word[next(iter(w_dir - c_dir))]}")
            return rec
        hedged = bool(_HEDGE.search(best.text)) and not _HEDGE.search(claim)
        if not best.numbers_ok:
            rec.reasons.append("the source does not report " + ", ".join(best.missing_numbers[:3])
                               + (f" here (it reports {', '.join(best.other_numbers[:3])})" if best.other_numbers else ""))
            rec.needs_review = True
        if hedged:
            m = _HEDGE.search(best.text)
            rec.reasons.append(f"the source states this tentatively (“{m.group(0)}”)")
        if missing:
            rec.reasons.append("the source does not mention " + ", ".join(missing[:3]))
        needs_direction = bool(c_dir) and not (c_dir & w_dir) and not claim_neg
        if needs_direction:
            word = {"up": "an increase", "down": "a decrease"}[next(iter(c_dir))]
            rec.reasons.append(f"the passage does not state {word}")
        if (best.coverage >= self.SUPPORT_THRESHOLD and best.numbers_ok and not hedged and not missing
                and not needs_direction):
            rec.verdict = "supports"
        elif not rec.reasons:
            rec.reasons.append("the passage is related but does not clearly state the claim")
        return rec

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _base(evidence: EvidenceText) -> dict:
        return {"source_id": evidence.source_id, "basis": evidence.basis if evidence.has_text else "title",
                "checked": iso()[:10], "design": evidence.design, "year": evidence.year,
                "retracted": evidence.retracted, "peer_reviewed": evidence.peer_reviewed,
                "first_author": evidence.first_author, "link": evidence.link}

    def _windows(self, claim: str, evidence: EvidenceText, limit: int = 5) -> list[_Window]:
        terms = _claim_terms(claim)
        if not terms:
            return []
        total = sum(terms.values())
        claim_numbers = _numbers(claim)
        claim_dirs = _directions(claim, set())
        claim_dir_keys = {_norm(w) for w in _words(claim) if w.lower() in _UP | _DOWN} & set(terms)
        candidates: list[_Window] = []
        sentences: list[tuple[str, str]] = []
        for location, text in evidence.segments:
            sentences.extend((location, sentence) for sentence in split_sentences(text))
        spans: list[tuple[str, str, bool]] = [(loc, text, False) for loc, text in sentences]
        for (loc_a, a), (loc_b, b) in zip(sentences, sentences[1:]):
            location = loc_a if loc_a == loc_b else f"{loc_a} and {loc_b.split(': ')[-1]}"
            spans.append((location, f"{a} {b}", True))
        for location, span, is_pair in spans:
            words = {_norm(w) for w in _words(span)}
            index = _index(words)
            matched = {t for t in terms if _present(t, words, index)}
            coverage = sum(terms[t] for t in matched) / total
            found = _numbers(span)
            missing = [n[3] for n in claim_numbers if not _number_matches(n, found, evidence.year)]
            others = [f[3] for f in found if f[2] or "." in f[3]] if missing else []
            rank = coverage - (0.03 if is_pair else 0.0) + (0.12 if claim_numbers and not missing else 0.0)
            if claim_dirs and claim_dirs & _directions(span, set()):
                rank += 0.05
            if claim_dir_keys & matched:
                rank += 0.04  # the claim's own verb ("reduced"), not only a word with the same direction
            rank += _location_prior(location)
            candidates.append(_Window(location, span, coverage, matched, not missing, missing, others, rank))
        # Prefer the passage that states the claim's numbers, then the best overlap, then the shorter passage.
        candidates.sort(key=lambda w: (-w.rank, len(w.text)))
        return candidates[:limit]

    @staticmethod
    def _quote(text: str, matched: set[str], limit: int = 420) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) <= limit:
            return text
        # Centre the excerpt on the first matched term.
        lowered = text.lower()
        first = min((lowered.find(m[:5]) for m in matched if lowered.find(m[:5]) >= 0), default=0)
        start = max(0, first - limit // 3)
        return ("…" if start else "") + truncate(text[start:], limit)

    # ------------------------------------------------------------------ model refinement
    def _refine_with_model(self, claim: str, evidence: EvidenceText, record: EvidenceRecord, *, privacy: str,
                           allow_external: bool) -> EvidenceRecord | None:
        from ..ai import AIRequest, ProviderError
        from ..sentinel import UNTRUSTED_RULE, wrap_untrusted

        windows = self._windows(claim, evidence, limit=6)
        if not windows:
            return None
        listing = "\n".join(wrap_untrusted(f"[P{i}] ({w.location}) {truncate(w.text, 700)}", f"passage {i}")
                            for i, w in enumerate(windows, 1))
        prompt = (f"CLAIM:\n{claim}\n\nPASSAGES FROM ONE SOURCE (“{truncate(evidence.title, 160)}”):\n"
                  f"{listing}\n\nDecide whether these passages support the claim. Answer with JSON: "
                  '{"verdict": "supports" | "partial" | "contradicts" | "not-addressed", "passages": [numbers], '
                  '"reason": "one sentence"}. "supports" only if a passage states the claim, including every number '
                  "in it. Use only the passages; do not use outside knowledge.")
        system = ("You check scientific claims against source passages, strictly and literally. " + UNTRUSTED_RULE)
        req = AIRequest.simple("verify", prompt, system=system, tier="light", json_mode=True, max_tokens=300,
                               privacy=privacy, allow_external=allow_external, purpose="claim verification")
        try:
            result = self.router.complete(req)
        except ProviderError:
            return None
        except Exception:  # noqa: BLE001 - verification must not fail because a model misbehaved
            log.exception("model verification failed")
            return None
        if result.provider == "extractive" or not isinstance(result.data, dict):
            return None
        verdict = str(result.data.get("verdict") or "").strip().lower()
        if verdict not in ("supports", "partial", "contradicts", "not-addressed"):
            return None
        picked = []
        for n in result.data.get("passages") or []:
            try:
                idx = int(str(n).lstrip("Pp"))
            except ValueError:
                continue
            if 1 <= idx <= len(windows):
                picked.append(windows[idx - 1])
        chosen = picked[0] if picked else windows[0]
        out = EvidenceRecord(**{**self._base(evidence), "basis": basis_of(chosen.location, evidence.basis),
                                "verdict": verdict, "location": chosen.location,
                                "quote": self._quote(chosen.text, chosen.matched) if verdict != "not-addressed" else None,
                                "score": round(chosen.coverage, 2), "method": f"model:{result.provider}"})
        reason = truncate(str(result.data.get("reason") or "").strip(), 240)
        if reason:
            out.reasons.append(f"model: {reason}")
        if verdict == "supports" and not chosen.numbers_ok:
            out.verdict, out.needs_review = "partial", True
            out.reasons.append("the source does not report " + ", ".join(chosen.missing_numbers[:3]))
        if verdict == "supports" and record.verdict == "contradicts":
            out.needs_review = True
            out.reasons.append("SYNAPSE's text check found a possible contradiction; please review")
        if verdict == "contradicts":
            out.needs_review = True
        return out


# ---------------------------------------------------------------------------------------------- aggregation

def aggregate_verdict(records: list[EvidenceRecord]) -> dict:
    """Combine per-source verdicts into one verdict for the claim.

    Returns ``verdict`` (verified, disputed, contradicted, possible-contradiction, partial, not-supported,
    unverifiable, retracted, unchecked), the vault ``status`` to set (None: leave it), counts and a short summary.
    """
    if not records:
        return {"verdict": "unchecked", "status": None, "counts": {}, "summary": "Not checked yet."}
    user = [r for r in records if r.by == "user"]
    pool = user if user else records
    live = [r for r in pool if not r.retracted]
    counts: dict[str, int] = {}
    for r in live:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    supports = [r for r in live if r.verdict == "supports"]
    contra = [r for r in live if r.verdict == "contradicts"]
    confirmed_contra = [r for r in contra if r.confirmed]
    retracted_support = [r for r in pool if r.retracted and r.verdict in ("supports", "partial")]
    if retracted_support and not supports:
        return {"verdict": "retracted", "status": "retracted-source", "counts": counts,
                "summary": "The only supporting source has been retracted."}
    if supports and confirmed_contra:
        verdict, status = "disputed", "disputed"
    elif confirmed_contra:
        verdict, status = "contradicted", "disputed"
    elif contra and not supports:
        verdict, status = "possible-contradiction", None
    elif supports:
        verdict, status = ("verified", "user-verified" if any(r.by == "user" for r in supports) else "source-supported")
        if contra:
            verdict = "verified-with-doubt"
    elif counts.get("partial"):
        verdict, status = "partial", None
    elif counts.get("not-addressed"):
        verdict, status = "not-supported", None
    else:
        verdict, status = "unverifiable", None
    basis = sorted({r.basis for r in supports}) if supports else []
    parts = [f"{n} {v.replace('-', ' ')}" for v, n in sorted(counts.items())]
    summary = ", ".join(parts) if parts else "no accessible text"
    if basis == ["abstract"]:
        summary += " (abstract-level check)"
    return {"verdict": verdict, "status": status, "counts": counts, "summary": summary,
            "supporting": len(supports), "contradicting": len(contra), "confirmed_contradictions": len(confirmed_contra),
            "independent_support": len({(r.first_author or r.source_id).lower() for r in supports})}
