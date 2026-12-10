"""Multi-label, hierarchical domain classification.

The keyword classifier is deterministic, explainable and always available: every domain in the
taxonomy has a lexicon, and a note's domains are the ones whose distinctive terms it actually uses.
A language model may *refine* the result, but only by choosing among known domains; a new domain is
proposed to the user (never created silently) when the model insists nothing fits.

Scoring rewards distinct matching terms over repetition, longer (more specific) terms over short ones,
and matches in the title over matches in the body, so a note about dengue vaccines is filed under
Vaccines and Virology rather than under every domain that happens to mention "transmission".
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

from .taxonomy import DOMAINS, domain_group, domain_label

# Short or everyday keywords that are only meaningful together with other evidence.
_WEAK = {"ade", "ev", "amr", "hai", "ipc", "ppe", "rsv", "car", "cars", "engine", "bias", "exposure", "mars", "tick",
         "colony", "culture medium", "fitness", "adaptation", "niche", "dose", "patient", "patients", "clinical",
         "transmission", "infection", "infected", "protein", "proteins", "cell", "species", "gene", "genes",
         "efficacy", "booster", "inhibitor", "treatment", "therapy", "craft", "cooking", "hobby", "drug", "drugs"}


@dataclass
class DomainScore:
    key: str
    label: str
    group: str
    score: float
    hits: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "group": self.group, "score": round(self.score, 3),
                "hits": self.hits[:8]}


@dataclass
class Classification:
    primary: str | None
    secondary: list[str]
    scores: list[DomainScore]
    method: str = "keywords"

    @property
    def domains(self) -> list[str]:
        return ([self.primary] if self.primary else []) + self.secondary

    def as_dict(self) -> dict:
        return {"primary": self.primary, "secondary": self.secondary, "method": self.method,
                "scores": [s.as_dict() for s in self.scores]}


@lru_cache(maxsize=4)
def _matcher(version: int) -> tuple[re.Pattern, dict[str, list[str]]]:  # noqa: ARG001 - cache key only
    owners: dict[str, list[str]] = {}
    for dom in DOMAINS.values():
        for kw in dom.keywords:
            owners.setdefault(kw.lower(), []).append(dom.key)
    keywords = sorted(owners, key=len, reverse=True)
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(k) for k in keywords) + r")(?![\w-])", re.I)
    return pattern, owners


def _version() -> int:
    return len(DOMAINS) * 1000 + sum(len(d.keywords) for d in DOMAINS.values())


def _weight(keyword: str) -> float:
    words = keyword.count(" ") + keyword.count("-") + 1
    if keyword in _WEAK:
        return 0.35
    if len(keyword) <= 3:
        return 0.6
    return 1.0 + 0.45 * (words - 1)


def score_domains(title: str, text: str) -> list[DomainScore]:
    pattern, owners = _matcher(_version())
    counts: dict[str, dict[str, float]] = {}

    def scan(chunk: str, boost: float) -> None:
        for m in pattern.finditer(chunk or ""):
            kw = m.group(0).lower()
            for dom in owners.get(kw, ()):
                counts.setdefault(dom, {})
                counts[dom][kw] = counts[dom].get(kw, 0.0) + boost

    scan(title, 2.5)
    scan((text or "")[:20000], 1.0)
    out = []
    for dom, hits in counts.items():
        score = 0.0
        for kw, n in hits.items():
            score += _weight(kw) * (1.0 + math.log(n)) if n >= 1 else _weight(kw) * n
        # A domain supported only by weak/short terms is not credible on its own.
        if all(kw in _WEAK or len(kw) <= 3 for kw in hits) and len(hits) < 3:
            score *= 0.5
        out.append(DomainScore(dom, domain_label(dom), domain_group(dom), score,
                               sorted(hits, key=lambda k: -hits[k])))
    out.sort(key=lambda s: -s.score)
    return out


def classify(title: str, text: str = "", *, max_domains: int = 4, min_score: float = 1.4) -> Classification:
    scores = score_domains(title, text)
    if not scores or scores[0].score < min_score:
        return Classification(None, [], scores[:5])
    top = scores[0].score
    chosen = [s for s in scores if s.score >= max(min_score, 0.4 * top)][:max_domains]
    return Classification(chosen[0].key, [s.key for s in chosen[1:]], scores[:8])


def valid_domain(key: str | None) -> str | None:
    if not key:
        return None
    key = str(key).strip().lower().replace(" ", "-").replace("_", "-")
    if key in DOMAINS:
        return key
    for dom in DOMAINS.values():
        if dom.label.lower() == key.replace("-", " ") or dom.label.lower().replace(" & ", "-and-") == key:
            return dom.key
    return None


def refine_with_model(router, title: str, text: str, base: Classification, *, privacy: str = "personal",
                      allow_external: bool = False) -> Classification:
    """Ask the light model to choose among known domains. Falls back to ``base`` on any failure."""
    from ..ai import AIRequest, ProviderError

    options = [s.key for s in base.scores[:8]] or []
    catalogue = ", ".join(sorted(DOMAINS))
    prompt = (
        f"Classify this note into knowledge domains.\nTitle: {title}\nText: {text[:2500]}\n\n"
        f"Allowed domain keys: {catalogue}\nKeyword candidates: {', '.join(options) or 'none'}\n"
        'Reply with JSON: {"primary": "<key>", "secondary": ["<key>", ...]} using only allowed keys '
        "(at most 3 secondary)."
    )
    req = AIRequest.simple("classify", prompt, tier="light", json_mode=True, max_tokens=200, privacy=privacy,
                           allow_external=allow_external, purpose="domain classification")
    try:
        result = router.complete(req)
    except ProviderError:
        return base
    data = result.data if isinstance(result.data, dict) else {}
    primary = valid_domain(data.get("primary"))
    if not primary:
        return base
    secondary = [d for d in (valid_domain(x) for x in (data.get("secondary") or [])[:3]) if d and d != primary]
    return Classification(primary, list(dict.fromkeys(secondary)), base.scores, method=f"model:{result.provider}")
