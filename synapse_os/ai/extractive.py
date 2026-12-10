"""The no-language-model provider.

When neither a local model nor Claude is available, SYNAPSE still answers from your notes and from
retrieved sources by *selecting* the most relevant sentences (with their citations) instead of
generating new text. Results are clearly labelled "extractive mode", so they are never mistaken for
AI synthesis.
"""

from __future__ import annotations

import math
import time
from collections import Counter

from ..util import light_stem, split_sentences, tokenize
from .base import AIRequest, AIResult, OnText, Provider, ProviderUnavailable


def _terms(text: str) -> list[str]:
    return [light_stem(t) for t in tokenize(text)]


def rank_sentences(question: str, passages: list[dict], limit: int = 6) -> list[tuple[float, str, dict]]:
    """Score sentences from passages by overlap with the question (BM25-like saturation)."""
    q = set(_terms(question))
    scored = []
    df: Counter = Counter()
    sentence_rows = []
    for passage in passages:
        for sentence in split_sentences(passage.get("text", "")):
            if len(sentence) < 25 or len(sentence) > 600:
                continue
            terms = _terms(sentence)
            if not terms:
                continue
            sentence_rows.append((sentence, terms, passage))
            df.update(set(terms))
    n = max(len(sentence_rows), 1)
    for sentence, terms, passage in sentence_rows:
        tf = Counter(terms)
        score = 0.0
        for term in q:
            if term in tf:
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * (tf[term] * 2.2) / (tf[term] + 1.2)
        score /= (1 + 0.002 * len(sentence))
        if score > 0:
            scored.append((score, sentence, passage))
    scored.sort(key=lambda x: -x[0])
    seen, out = set(), []
    for score, sentence, passage in scored:
        key = sentence.lower()[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append((score, sentence, passage))
        if len(out) >= limit:
            break
    return out


def summarize_text(text: str, max_sentences: int = 4) -> str:
    sentences = [s for s in split_sentences(text) if 30 <= len(s) <= 500]
    if not sentences:
        return text[:400]
    freq = Counter(t for s in sentences for t in _terms(s))
    scored = [(sum(freq[t] for t in set(_terms(s))) / (len(_terms(s)) ** 0.7 + 1), i, s) for i, s in enumerate(sentences)]
    best = sorted(sorted(scored, key=lambda x: -x[0])[:max_sentences], key=lambda x: x[1])
    return " ".join(s for _, _, s in best)


class ExtractiveProvider(Provider):
    name = "extractive"
    label = "No language model (extractive mode)"
    local = True
    external = False

    def available(self) -> tuple[bool, str]:
        return True, "always available: selects sentences from your notes and sources, generates nothing"

    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        started = time.perf_counter()
        if req.task == "answer":
            question = req.context.get("question") or (req.messages[-1].content if req.messages else "")
            passages = req.context.get("passages") or []
            picked = rank_sentences(question, passages)
            if not picked:
                text = ("I could not find anything relevant in your notes or in the retrieved sources, and no "
                        "language model is available to reason about it.")
            else:
                lines = [f"- {sentence} {passage.get('ref', '')}".rstrip() for _, sentence, passage in picked]
                text = ("**Most relevant passages** (extractive mode: these sentences are quoted from your notes and "
                        "sources; no AI synthesis was performed):\n\n" + "\n".join(lines))
        elif req.task == "summarize":
            text = summarize_text(req.context.get("text") or (req.messages[-1].content if req.messages else ""))
        else:
            raise ProviderUnavailable(f"the '{req.task}' task needs a language model")
        if on_text:
            on_text(text)
        return AIResult(text=text, provider=self.name, provider_label=self.label, model=None,
                        duration_ms=int((time.perf_counter() - started) * 1000))
