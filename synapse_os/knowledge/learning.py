"""MENTOR's learning tools: flashcards with spaced repetition, quizzes, mastery indicators, gaps, paths, guides.

Flashcards live in ordinary "deck" notes, one card per line in the format of the Obsidian Spaced Repetition plugin
(``question::answer <!--SR:!2026-12-10,4,250-->``), so they can be reviewed in SYNAPSE or in Obsidian and survive
without SYNAPSE. Scheduling is a small SM-2 variant writing that same comment.

Cards and quizzes can always be made without any AI model, from what the note itself records: its summary, its
established relationships and the numbers in its claims. When a language model is available it can suggest more;
those are labelled as AI-generated and are discarded when they contain numbers or names the note does not.

Mastery indicators come only from evidence of what you can recall: flashcard reviews, quiz answers and your own
self-assessments (which count for less). Opening or reading a note is never counted. Indicators are estimates
with the evidence they rest on, not facts about you.
"""

from __future__ import annotations

import math
import random
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

import networkx as nx

from ..config import privacy_rank
from ..util import dumps, iso, loads, new_id, normalize_name, truncate, utcnow
from ..vault.markdown import parse_note, split_wikilink

_SR = re.compile(r"\s*<!--SR:!(\d{4}-\d{2}-\d{2}),(\d+),(\d+)-->")
_WIKILINK = re.compile(r"\[\[([^\[\]\n]+?)\]\]")
_NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?%?)(?![\w.])")
NUMBER_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "twelve", "hundred")
GRADES = {"again": 0, "hard": 1, "good": 2, "easy": 3}
NEW_PER_DAY = 20
BASE_EASE, MIN_EASE, MAX_INTERVAL = 250, 130, 36500
HALF_LIFE_DAYS = 45.0
SELF_WEIGHT = 0.5             # what you say about yourself counts half as much as what you can recall
STALE_DAYS = 60
# Only claims you made or that sources support become cards: memorising unchecked AI output would make mistakes stick.
CARDABLE_CLAIMS = {"user-verified", "source-supported", "source-excerpt", "user-asserted"}
QUESTION_RELATIONS_EXCLUDED = {"related_to", "mentions", "links_to", "same_as", "contradicts", "supported_by"}
LEVELS = {"none": "not assessed", "thin": "too little evidence", "weak": "needs work", "developing": "developing",
          "strong": "strong"}

CARD_SYSTEM = (
    "You are MENTOR, a careful tutor. Write flashcards that test understanding of the note you are given. Use only "
    "what the note states: do not add facts, numbers, names or sources that are not in it. Each card has a short "
    "question (front) and a concise answer (back, at most 25 words). Prefer mechanisms, definitions, distinctions "
    "and causes over trivia.")
QUIZ_SYSTEM = (
    "You are MENTOR, a careful tutor. Write multiple-choice questions that test understanding of the notes you are "
    "given. Use only what the notes state. Each question has exactly four options, one of them correct; the wrong "
    "options must be plausible but clearly wrong according to the notes. Give a one-sentence explanation that "
    "cites the note it comes from.")


class LearningError(ValueError):
    """A learning request that cannot be met as asked (explained in the message)."""


def _today() -> date:
    return utcnow().date()


def _clean_card_text(text: str, limit: int = 300) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).replace("::", ":").strip()
    return truncate(text, limit)


def schedule(grade: str, interval: int | None, ease: int | None, today: date) -> tuple[date, int, int]:
    """SM-2-style scheduling. Returns (due date, interval in days, ease in percent)."""
    if grade not in GRADES:
        raise LearningError(f"Grade must be one of {', '.join(GRADES)}.")
    interval = int(interval or 0)
    ease = int(ease or BASE_EASE)
    if grade == "again":
        return today, 1, max(MIN_EASE, ease - 20)  # forgotten: once more today, then from the start
    if grade == "hard":
        ease = max(MIN_EASE, ease - 15)
        interval = max(1, round(interval * 1.2))
    elif grade == "good":
        interval = 1 if interval == 0 else max(interval + 1, round(interval * ease / 100))
    else:
        ease += 15
        interval = 4 if interval == 0 else max(interval + 1, round(interval * ease / 100 * 1.3))
    interval = min(MAX_INTERVAL, interval)
    return today + timedelta(days=interval), interval, ease


class LearningService:
    def __init__(self, app):
        self.app = app
        self.db = app.db

    # ================================================================================== helpers
    def _resolve(self, name: str | None) -> str | None:
        if not name:
            return None
        m = _WIKILINK.search(str(name))
        target = split_wikilink(m.group(1))[0] if m else str(name)
        row = self.app.notes.find_by_name(target.rsplit("/", 1)[-1])
        return row["id"] if row else None

    def _concept_for_card(self, card) -> str:
        concept = self._resolve(card["source_note"])
        if concept is None:
            for m in _WIKILINK.finditer(f"{card['front']} {card['back']}"):
                concept = self._resolve(m.group(0))
                if concept:
                    break
        return concept or card["note_id"]

    def _note(self, ref: str):
        row = self.db.one("SELECT * FROM notes WHERE id = ?", (ref,))
        if row is None:
            row = self.app.notes.find_by_name(ref)
        if row is None:
            raise LookupError(ref)
        return row

    def _record(self, kind: str, note_id: str | None, *, card_id: str | None = None, score: float,
                max_score: float, detail: dict) -> None:
        self.db.execute("INSERT INTO learning_events(ts, kind, note_id, card_id, score, max_score, detail) "
                        "VALUES(?,?,?,?,?,?,?)", (iso(), kind, note_id, card_id, score, max_score, dumps(detail)))

    # ================================================================================== flashcards
    def due_cards(self, *, limit: int = 50, deck: str | None = None, today: date | None = None) -> dict:
        """Cards to review now: overdue and due cards first, then a limited number of new ones."""
        today = today or _today()
        params: list[Any] = [today.isoformat()]
        where = "f.due IS NOT NULL AND f.due <= ?"
        if deck:
            where += " AND f.note_id = ?"
            params.append(self._note(deck)["id"])
        due = self.db.query(f"SELECT f.*, n.title AS deck_title FROM flashcards f JOIN notes n ON n.id = f.note_id "
                            f"WHERE {where} ORDER BY f.due, f.id LIMIT ?", (*params, limit))
        started_today = self.db.scalar(
            "SELECT COUNT(DISTINCT card_id) FROM learning_events WHERE kind = 'flashcard' AND ts >= ? "
            "AND json_extract(detail, '$.was_new') = 1", (today.isoformat(),), 0)
        new_allowed = max(0, min(limit - len(due), NEW_PER_DAY - started_today))
        new_params: list[Any] = [*params[1:]]
        new = self.db.query("SELECT f.*, n.title AS deck_title FROM flashcards f JOIN notes n ON n.id = f.note_id "
                            "WHERE f.due IS NULL" + (" AND f.note_id = ?" if deck else "")
                            + " ORDER BY n.created, f.line LIMIT ?", (*new_params, new_allowed)) if new_allowed else []
        cards = []
        for row in [*due, *new]:
            concept = self._concept_for_card(row)
            state = "new" if row["due"] is None else ("overdue" if row["due"] < today.isoformat() else "due")
            cards.append({"id": row["id"], "front": row["front"], "back": row["back"], "deck": row["note_id"],
                          "deck_title": row["deck_title"], "concept": concept, "state": state, "due": row["due"],
                          "interval": row["interval"], "ease": row["ease"]})
        totals = self.db.one("SELECT SUM(CASE WHEN due IS NULL THEN 1 ELSE 0 END) AS new, "
                             "SUM(CASE WHEN due IS NOT NULL AND due <= ? THEN 1 ELSE 0 END) AS due, COUNT(*) AS cards "
                             "FROM flashcards", (today.isoformat(),))
        return {"cards": cards, "due": totals["due"] or 0, "new": totals["new"] or 0, "total": totals["cards"] or 0,
                "new_left_today": max(0, NEW_PER_DAY - started_today)}

    def review_card(self, card_id: str, grade: str, *, today: date | None = None) -> dict:
        """Record a review and write the next due date into the deck note."""
        today = today or _today()
        card = self.db.one("SELECT * FROM flashcards WHERE id = ?", (card_id,))
        if card is None:
            raise LookupError(card_id)
        due, interval, ease = schedule(grade, card["interval"], card["ease"], today)
        comment = f"<!--SR:!{due.isoformat()},{interval},{ease}-->"

        def mutate(doc) -> bool:
            for i, line in enumerate(doc.lines):
                if "::" in line and line.partition("::")[0].strip() == card["front"]:
                    doc.lines[i] = _SR.sub("", line).rstrip() + " " + comment
                    return True
            raise LookupError(f"{card_id} is no longer in its deck")

        self.app.notes.patch(card["note_id"], mutate, actor="user")
        concept = self._concept_for_card(card)
        self._record("flashcard", concept, card_id=card_id, score=GRADES[grade], max_score=3,
                     detail={"deck": card["note_id"], "grade": grade, "due": due.isoformat(), "interval": interval,
                             "ease": ease, "was_new": int(card["due"] is None)})
        return {"card": card_id, "grade": grade, "due": due.isoformat(), "interval": interval, "ease": ease,
                "concept": concept}

    # ---------------------------------------------------------------------------------- making cards
    def _structured_cards(self, row, text: str) -> list[dict]:
        """Cards from what the note records (no AI): its summary, established relationships and numeric claims."""
        title = row["title"]
        parsed = parse_note(text, row["path"])
        cards: list[dict] = []
        summary = (row["summary"] or parsed.summary or "").strip()
        if summary and len(summary.split()) >= 5:
            first = re.split(r"(?<=[.!?])\s+", summary)[0]
            cards.append({"front": f"What is {title}?", "back": first, "from": "summary"})
        graph = self.app.graph.graph()
        node_title = {nid: n["title"] for nid, n in graph.nodes.items()}
        for index in graph.adjacency.get(row["id"], []):
            e = graph.edges[index]
            if e["kind"] != "relation" or e["rel"] in QUESTION_RELATIONS_EXCLUDED or (e["status"] or "") not in \
                    ("accepted", "user", "verified", "source-supported", ""):
                continue
            src, dst = node_title.get(e["source"]), node_title.get(e["target"])
            if src and dst:
                cards.append({"front": f"{src} {e['label']} …?", "back": dst, "from": f"relationship {e['rel']}"})
        for claim in parsed.claims:
            status = claim.attrs.get("status") or "user-asserted"
            if status not in CARDABLE_CLAIMS:
                continue
            m = _NUMBER.search(claim.text) or re.search(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", claim.text, re.I)
            if m:
                cloze = claim.text[: m.start(1)] + "___" + claim.text[m.end(1):]
                cards.append({"front": cloze, "back": m.group(1), "from": f"claim ({status})"})
        return cards

    def _ai_cards(self, row, text: str, count: int) -> tuple[list[dict], str | None, str | None]:
        from ..ai import AIRequest, ProviderError
        from ..ingest.service import numbers_in, unsupported_numbers
        from ..sentinel import UNTRUSTED_RULE, wrap_untrusted

        privacy = row["privacy"] or "personal"
        prompt = (f"NOTE: {row['title']}\n\n" + wrap_untrusted(text[:8000], f"note {row['title']}")
                  + f'\n\nReturn JSON: {{"cards": [{{"front": "...", "back": "..."}}]}} with at most {count} cards.')
        req = AIRequest.simple("flashcards", prompt, system=CARD_SYSTEM + " " + UNTRUSTED_RULE, privacy=privacy,
                               allow_external=privacy_rank(privacy) <= privacy_rank("personal"), tier="light",
                               json_mode=True, max_tokens=1200, purpose="flashcards for a note")
        try:
            result = self.app.ai.complete(req)
        except ProviderError:
            return [], None, ("no language model is available for this note"
                              + (f" (it is {privacy}, so only a local model may read it)"
                                 if privacy_rank(privacy) > privacy_rank("personal") else ""))
        if result.provider == "extractive" or not isinstance(result.data, dict):
            return [], None, "no language model produced cards"
        known = numbers_in(text)
        vocabulary = set(re.findall(r"[a-z]{4,}", text.lower()))
        cards, dropped = [], 0
        for item in (result.data.get("cards") or [])[: count * 2]:
            if not isinstance(item, dict):
                continue
            front, back = _clean_card_text(item.get("front"), 200), _clean_card_text(item.get("back"), 300)
            words = set(re.findall(r"[a-z]{4,}", back.lower()))
            if len(front) < 8 or not back or unsupported_numbers(f"{front} {back}", known) or \
                    (words and not words & vocabulary):
                dropped += 1
                continue
            cards.append({"front": front, "back": back, "from": "ai"})
        label = result.provider_label + (f" · {result.model}" if result.model else "")
        note = f"{dropped} suggested card(s) were discarded because they went beyond the note" if dropped else None
        return cards[:count], label, note

    def make_cards(self, note_ref: str, *, count: int = 12, use_ai: bool = False) -> dict:
        """Create or extend the deck for a note. Existing cards (and their review history) are kept."""
        row = self._note(note_ref)
        if row["type"] in ("deck", "system", "conversation"):
            raise LearningError(f"Cards are made from knowledge notes, not from a {row['type']} note.")
        text = self.app.fs.read_text(row["path"])
        cards = self._structured_cards(row, text)
        ai_label, ai_note = None, None
        ai_cards: list[dict] = []
        if use_ai:
            ai_cards, ai_label, ai_note = self._ai_cards(row, text, count)
        deck = self.db.one("SELECT id FROM notes WHERE type = 'deck' AND json_extract(frontmatter, '$.source_note') "
                           "IN (?, ?)", (f"[[{row['title']}]]", row["title"]))
        existing = {normalize_name(r["front"]) for r in self.db.query(
            "SELECT front FROM flashcards WHERE note_id = ?", (deck["id"],))} if deck else set()

        def fresh(items: list[dict]) -> list[dict]:
            out = []
            for c in items:
                front, back = _clean_card_text(c["front"], 200), _clean_card_text(c["back"])
                key = normalize_name(front)
                if front and back and key not in existing:
                    existing.add(key)
                    out.append({"front": front, "back": back, "from": c["from"]})
            return out

        plain, suggested = fresh(cards)[:count], fresh(ai_cards)
        if not plain and not suggested:
            return {"deck": deck["id"] if deck else None, "added": 0, "ai": ai_label, "note": ai_note or (
                "no new cards: everything this note records is already in its deck" if deck else
                "this note has no summary, established relationships or numeric claims to make cards from yet")}
        sections: list[tuple[str, list[str]]] = []
        if plain:
            sections.append(("Cards", [f"{c['front']}::{c['back']}" for c in plain]))
        if suggested:
            sections.append((f"Cards suggested by AI ({ai_label}) — check them before relying on them",
                             [f"{c['front']}::{c['back']}" for c in suggested]))
        if deck is None:
            body = []
            for heading, lines in sections:
                body += [f"## {heading}", "", *lines, ""]
            ref = self.app.notes.create(
                note_type="deck", title=f"Flashcards — {row['title']}",
                summary=f"Flashcards for [[{row['title']}]]. Review them in SYNAPSE or with the Obsidian Spaced "
                        "Repetition plugin; edit or delete any card.",
                frontmatter={"source_note": f"[[{row['title']}]]", "tags": ["flashcards"],
                             "domain": row["domain"], "created_by": "synapse"},
                body_prefix="\n".join(body), privacy=row["privacy"],
                history="Deck created" + (f"; {len(suggested)} card(s) suggested by {ai_label}" if suggested else ""))
            deck_id = ref.id
        else:
            deck_id = deck["id"]

            def mutate(doc) -> bool:
                for heading, lines in sections:
                    doc.append_to_titled_section(heading, lines)
                return True

            self.app.notes.patch(deck_id, mutate, history=f"Added {len(plain) + len(suggested)} card(s)")
        return {"deck": deck_id, "added": len(plain) + len(suggested), "from_note": len(plain),
                "suggested_by_ai": len(suggested), "ai": ai_label, "note": ai_note}

    # ================================================================================== quizzes
    def _relation_questions(self, scope: set[str], rng: random.Random) -> list[dict]:
        graph = self.app.graph.graph()
        out = []
        for e in graph.edges:
            if e["kind"] != "relation" or e["rel"] in QUESTION_RELATIONS_EXCLUDED:
                continue
            if (e["status"] or "") not in ("accepted", "user", "verified", "source-supported", ""):
                continue
            if e["source"] not in scope and e["target"] not in scope:
                continue
            src, dst = graph.nodes[e["source"]], graph.nodes[e["target"]]
            same = {x["target"] for x in graph.edges if x["source"] == e["source"] and x["rel"] == e["rel"]}
            pool = [n for nid, n in graph.nodes.items() if nid not in same and nid != e["source"]
                    and n["type"] == dst["type"]]
            pool.sort(key=lambda n: (n["group"] != dst["group"], rng.random()))
            distractors = [n["title"] for n in pool[:3]]
            if len(distractors) < 2:
                continue
            out.append({"type": "relation", "prompt": f"{src['title']} {e['label']} …?", "correct": dst["title"],
                        "distractors": distractors, "note_id": e["source"] if e["source"] in scope else e["target"],
                        "explanation": f"Your notes record: {src['title']} —{e['label']}→ {dst['title']}"
                                       f" ({e['status'] or 'your own statement'})."})
        return out

    def _summary_questions(self, scope: set[str], rng: random.Random) -> list[dict]:
        rows = {r["id"]: r for r in self.db.query(
            "SELECT id, title, type, domain, aliases, summary FROM notes WHERE type NOT IN "
            "('system', 'conversation', 'deck', 'research') AND summary IS NOT NULL")}
        out = []
        for nid in scope:
            r = rows.get(nid)
            if r is None or len((r["summary"] or "").split()) < 6:
                continue
            stem = r["summary"]
            for name in sorted({r["title"], *loads(r["aliases"], [])}, key=len, reverse=True):
                stem = re.sub(re.escape(name), "____", stem, flags=re.I)
            pool = [x for x in rows.values() if x["id"] != nid and x["type"] == r["type"]]
            pool.sort(key=lambda x: (x["domain"] != r["domain"], rng.random()))
            distractors = [x["title"] for x in pool[:3]]
            if len(distractors) < 2:
                continue
            out.append({"type": "definition", "prompt": f"Which note is this? “{truncate(stem, 300)}”",
                        "correct": r["title"], "distractors": distractors, "note_id": nid,
                        "explanation": f"This is how your note “{r['title']}” summarises it."})
        return out

    def _ai_questions(self, scope_rows: list, count: int) -> tuple[list[dict], str | None, str | None]:
        from ..ai import AIRequest, ProviderError
        from ..ingest.service import numbers_in, unsupported_numbers
        from ..sentinel import UNTRUSTED_RULE, wrap_untrusted

        texts, privacy = [], "public"
        for r in scope_rows[:6]:
            texts.append(wrap_untrusted(self.app.fs.read_text(r["path"])[:3000], f"note {r['title']}"))
            privacy = max(privacy, r["privacy"] or "personal", key=privacy_rank)
        joined = "\n\n".join(texts)
        prompt = ("NOTES:\n\n" + joined + '\n\nReturn JSON: {"questions": [{"prompt": "...", "options": ["...", "...", '
                  '"...", "..."], "answer": 0, "explanation": "...", "note": "<title of the note it tests>"}]} with at '
                  f"most {count} questions.")
        req = AIRequest.simple("quiz", prompt, system=QUIZ_SYSTEM + " " + UNTRUSTED_RULE, privacy=privacy,
                               allow_external=privacy_rank(privacy) <= privacy_rank("personal"), tier="standard",
                               json_mode=True, max_tokens=1800, purpose="quiz from notes")
        try:
            result = self.app.ai.complete(req)
        except ProviderError:
            return [], None, "no language model is available for these notes"
        if result.provider == "extractive" or not isinstance(result.data, dict):
            return [], None, "no language model produced questions"
        known = numbers_in(joined)
        by_title = {normalize_name(r["title"]): r["id"] for r in scope_rows}
        out, dropped = [], 0
        for q in (result.data.get("questions") or [])[: count * 2]:
            try:
                options = [_clean_card_text(o, 200) for o in q["options"]]
                answer = int(q["answer"])
                note_id = by_title.get(normalize_name(q.get("note", "")))
                prompt_text = _clean_card_text(q["prompt"], 400)
            except (KeyError, TypeError, ValueError):
                dropped += 1
                continue
            if len(options) != 4 or len(set(map(normalize_name, options))) != 4 or not 0 <= answer < 4 \
                    or not note_id or unsupported_numbers(" ".join([prompt_text, *options]), known):
                dropped += 1
                continue
            out.append({"type": "ai", "prompt": prompt_text, "correct": options[answer],
                        "distractors": [o for i, o in enumerate(options) if i != answer], "note_id": note_id,
                        "explanation": _clean_card_text(q.get("explanation") or "", 400)})
        label = result.provider_label + (f" · {result.model}" if result.model else "")
        return out[:count], label, (f"{dropped} suggested question(s) were discarded" if dropped else None)

    def create_quiz(self, *, notes: list[str] | None = None, domain: str | None = None, count: int = 6,
                    use_ai: bool = False) -> dict:
        """A multiple-choice quiz on some notes, a discipline, or (by default) the notes you know least well."""
        count = max(1, min(int(count), 30))
        if notes:
            scope_rows = [self._note(ref) for ref in notes]
            title = "Quiz: " + ", ".join(r["title"] for r in scope_rows[:3]) + ("…" if len(scope_rows) > 3 else "")
        elif domain:
            scope_rows = self.db.query("SELECT * FROM notes WHERE (domain = ? OR domains LIKE ?) AND type NOT IN "
                                       "('system', 'conversation', 'deck')", (domain, f'%"{domain}"%'))
            title = f"Quiz: {domain}"
        else:
            gaps = self.gaps(limit=12)["notes"]
            scope_rows = [self._note(g["note_id"]) for g in gaps]
            title = "Quiz: what you know least well"
        if not scope_rows:
            raise LearningError("There are no notes to make a quiz from.")
        quiz_id = new_id("quz", 10)
        rng = random.Random(quiz_id)
        scope = {r["id"] for r in scope_rows}
        pool = self._relation_questions(scope, rng) + self._summary_questions(scope, rng)
        rng.shuffle(pool)
        chosen, per_note = [], defaultdict(int)
        for q in pool:  # spread questions over the notes
            if len(chosen) < count and per_note[q["note_id"]] < max(2, math.ceil(count / len(scope))):
                chosen.append(q)
                per_note[q["note_id"]] += 1
        provider, note = "structure", None
        if use_ai and len(chosen) < count:
            extra, label, note = self._ai_questions(scope_rows, count - len(chosen))
            chosen += extra
            provider = label or provider
        if not chosen:
            raise LearningError(note or "These notes do not record enough yet (summaries or established relationships) "
                                        "to make questions from without a language model.")
        questions = []
        for i, q in enumerate(chosen, 1):
            options = [q["correct"], *q["distractors"][:3]]
            rng.shuffle(options)
            questions.append({"id": f"q{i}", "type": q["type"], "prompt": q["prompt"], "options": options,
                              "answer": options.index(q["correct"]), "note_id": q["note_id"],
                              "explanation": q["explanation"]})
        self.db.execute("INSERT INTO quizzes(id, created, title, scope, questions, status, provider) "
                        "VALUES(?,?,?,?,?,?,?)", (quiz_id, iso(), title, dumps({"notes": sorted(scope),
                                                                                "domain": domain}),
                                                  dumps(questions), "open", provider))
        out = self.get_quiz(quiz_id)
        if note:
            out["note"] = note
        return out

    def get_quiz(self, quiz_id: str) -> dict:
        row = self.db.one("SELECT * FROM quizzes WHERE id = ?", (quiz_id,))
        if row is None:
            raise LookupError(quiz_id)
        graded = row["status"] == "graded"
        questions = loads(row["questions"], [])
        if not graded:  # the answer key stays on this computer until the quiz is answered
            questions = [{k: v for k, v in q.items() if k not in ("answer", "explanation")} for q in questions]
        return {"id": row["id"], "title": row["title"], "created": row["created"], "status": row["status"],
                "provider": row["provider"], "questions": questions, "score": row["score"],
                "max_score": row["max_score"], "graded": row["graded"]}

    def answer_quiz(self, quiz_id: str, answers: dict[str, int]) -> dict:
        row = self.db.one("SELECT * FROM quizzes WHERE id = ?", (quiz_id,))
        if row is None:
            raise LookupError(quiz_id)
        questions = loads(row["questions"], [])
        valid = {q["id"] for q in questions}
        if any(k not in valid for k in answers):
            raise LearningError("Some answers do not belong to this quiz.")
        results, score, answered = [], 0, 0
        for q in questions:
            chosen = answers.get(q["id"])
            if chosen is None:
                results.append({"id": q["id"], "answered": False, "answer": q["answer"],
                                "explanation": q["explanation"]})
                continue
            if not 0 <= int(chosen) < len(q["options"]):
                raise LearningError(f"Answer {q['id']} must be one of the {len(q['options'])} options.")
            answered += 1
            correct = int(chosen) == q["answer"]
            score += int(correct)
            results.append({"id": q["id"], "answered": True, "chosen": int(chosen), "correct": correct,
                            "answer": q["answer"], "explanation": q["explanation"], "note_id": q["note_id"],
                            "type": q["type"]})
        with self.db.transaction():  # graded once, with all of its evidence, or not at all
            claimed = self.db.execute("UPDATE quizzes SET status = 'graded', score = ?, max_score = ?, graded = ? "
                                      "WHERE id = ? AND status = 'open'", (score, answered, iso(), quiz_id)).rowcount
            if not claimed:
                raise LearningError("This quiz has already been answered.")
            for r in results:
                if r["answered"]:
                    self._record("quiz", r.pop("note_id"), score=int(r["correct"]), max_score=1,
                                 detail={"quiz": quiz_id, "question": r["id"], "type": r.pop("type"),
                                         "chosen": r["chosen"]})
        concepts = sorted({q["note_id"] for q in questions if answers.get(q["id"]) is not None})
        return {"quiz": quiz_id, "score": score, "answered": answered, "questions": len(questions),
                "results": results, "mastery": [self.mastery_of(c) for c in concepts]}

    # ================================================================================== evidence and mastery
    def self_assess(self, note_ref: str, level: int, comment: str | None = None) -> dict:
        """Your own judgement of how well you know something (1 = not at all ... 5 = could teach it)."""
        if not 1 <= int(level) <= 5:
            raise LearningError("Level must be from 1 (not at all) to 5 (could teach it).")
        row = self._note(note_ref)
        self._record("self-assessment", row["id"], score=int(level) - 1, max_score=4,
                     detail={"comment": (comment or "").strip()[:500] or None})
        return self.mastery_of(row["id"])

    def _mastery_rows(self, note_ids: list[str] | None = None) -> dict[str, dict]:
        sql = "SELECT note_id, ts, kind, score, max_score FROM learning_events WHERE note_id IS NOT NULL"
        params: list[Any] = []
        if note_ids is not None:
            sql += f" AND note_id IN ({','.join('?' * len(note_ids))})"
            params += note_ids
        now = datetime.now(timezone.utc)
        acc: dict[str, dict] = {}
        for r in self.db.query(sql, params):
            if not r["max_score"]:
                continue
            try:
                age = max(0.0, (now - datetime.fromisoformat(r["ts"])).total_seconds() / 86400)
            except ValueError:
                continue
            weight = 0.5 ** (age / HALF_LIFE_DAYS) * (SELF_WEIGHT if r["kind"] == "self-assessment" else 1.0)
            a = acc.setdefault(r["note_id"], {"w": 0.0, "v": 0.0, "counts": defaultdict(int), "last": r["ts"]})
            a["w"] += weight
            a["v"] += weight * (r["score"] / r["max_score"])
            a["counts"][r["kind"]] += 1
            a["last"] = max(a["last"], r["ts"])
        return acc

    def _level(self, a: dict | None) -> dict:
        if not a or a["w"] <= 0:
            return {"level": "none", "label": LEVELS["none"], "score": None, "evidence": {}, "last": None,
                    "basis": "No card reviews, quiz answers or self-assessments yet. Reading a note is never counted."}
        value = a["v"] / a["w"]
        counts = dict(a["counts"])
        recall = counts.get("flashcard", 0) + counts.get("quiz", 0)
        level = "thin" if recall + counts.get("self-assessment", 0) < 3 else \
            "strong" if value >= 0.85 and recall >= 3 else "developing" if value >= 0.65 else "weak"
        parts = [f"{n} {name}" for name, n in (("card review(s)", counts.get("flashcard", 0)),
                                                ("quiz answer(s)", counts.get("quiz", 0)),
                                                ("self-assessment(s)", counts.get("self-assessment", 0))) if n]
        stale = (datetime.now(timezone.utc) - datetime.fromisoformat(a["last"])).days >= STALE_DAYS
        return {"level": level, "label": LEVELS[level], "score": round(value, 3), "evidence": counts,
                "last": a["last"], "review_suggested": stale,
                "basis": "Estimated from " + ", ".join(parts) + " (recent ones count more). Reading a note is never "
                         "counted."}

    def mastery_of(self, note_id: str) -> dict:
        row = self._note(note_id)
        return {"note_id": row["id"], "title": row["title"], **self._level(self._mastery_rows([row["id"]]).get(row["id"]))}

    def mastery(self, *, domain: str | None = None, limit: int = 200) -> dict:
        rows = self._mastery_rows()
        notes = {r["id"]: r for r in self.db.query(
            "SELECT id, title, domain, type FROM notes WHERE id IN (" + ",".join("?" * len(rows)) + ")",
            list(rows))} if rows else {}
        items = []
        for nid, a in rows.items():
            n = notes.get(nid)
            if n is None or (domain and n["domain"] != domain):
                continue
            items.append({"note_id": nid, "title": n["title"], "domain": n["domain"], **self._level(a)})
        items.sort(key=lambda x: (x["score"] is None, x["score"] or 0))
        counts = defaultdict(int)
        for item in items:
            counts[item["level"]] += 1
        return {"notes": items[:limit], "counts": dict(counts),
                "note": "Indicators estimate what you can recall, from your answers only. They are not grades."}

    def gaps(self, *, limit: int = 20) -> dict:
        """What may be worth studying: important, well-connected notes you have not shown you can recall."""
        graph = self.app.graph.graph()
        assessed = self._mastery_rows()
        weights = self.app.discovery.weights()
        out = []
        for nid, n in graph.nodes.items():
            if n["type"] in ("deck", "conversation", "research", "source", "document", "project", "personal"):
                continue
            level = self._level(assessed.get(nid))
            if level["level"] == "strong" and not level.get("review_suggested"):
                continue
            centrality = math.log1p(n["degree"])
            interest = 1 + weights.get(f"domain:{n['domain']}", 0.0)
            need = {"none": 1.0, "thin": 0.8, "weak": 1.2, "developing": 0.6, "strong": 0.4}[level["level"]]
            score = need * (1 + centrality) * interest * (1 + 0.2 * (n["importance"] or 0))
            out.append({"note_id": nid, "title": n["title"], "domain": n["domain"], "level": level["label"],
                        "score": round(score, 3), "why": ("never assessed" if level["level"] == "none" else
                                                           level["basis"]) + f"; {n['degree']} connection(s)"})
        out.sort(key=lambda x: -x["score"])
        return {"notes": out[:limit]}

    def learning_path(self, note_ref: str, *, depth: int = 4) -> dict:
        """What to learn first: the prerequisites recorded in your notes ("is a prerequisite for"), in order."""
        target = self._note(note_ref)
        graph = self.app.graph.graph()
        prereq = nx.DiGraph()
        for e in graph.edges:
            if e["rel"] == "prerequisite_for" and e["kind"] == "relation" and (e["status"] or "") != "rejected":
                prereq.add_edge(e["source"], e["target"])
        needed = {target["id"]}
        frontier = {target["id"]}
        for _ in range(depth):
            frontier = {p for f in frontier if f in prereq for p in prereq.predecessors(f)} - needed
            needed |= frontier
        sub = prereq.subgraph(needed).copy()
        while not nx.is_directed_acyclic_graph(sub):  # a cycle in your notes: study it in any order
            sub.remove_edge(*nx.find_cycle(sub)[0])
        order = list(nx.topological_sort(sub)) if sub.number_of_nodes() else [target["id"]]
        assessed = self._mastery_rows(order)
        steps = [{"note_id": nid, "title": graph.nodes.get(nid, {}).get("title") or self._note(nid)["title"],
                  "is_target": nid == target["id"], **self._level(assessed.get(nid))} for nid in order]
        out: dict[str, Any] = {"target": {"id": target["id"], "title": target["title"]}, "steps": steps}
        if len(steps) == 1:
            related = sorted((graph.nodes[x] for x in graph.g.neighbors(target["id"])), key=lambda n: -n["degree"]) \
                if target["id"] in graph.g else []
            out["related"] = [{"note_id": n["id"], "title": n["title"]} for n in related[:8]]
            out["note"] = ("No prerequisites are recorded for this note. Add relationships such as "
                           "“- prerequisite_for:: [[This note]]” to the notes it builds on to get a study order.")
        return out

    # ================================================================================== study guides
    def study_guide(self, note_ref: str, *, save: bool = False) -> dict:
        """A study outline built from your own notes (no AI): summary, prerequisites, key claims with their evidence
        status, connections, open questions and what to review."""
        row = self._note(note_ref)
        parsed = parse_note(self.app.fs.read_text(row["path"]), row["path"])
        path = self.learning_path(row["id"])
        graph = self.app.graph.graph()
        lines = [f"# Study guide: {row['title']}", "", f"Built from [[{row['title']}]] and the notes it connects to.",
                 ""]
        if row["summary"] or parsed.summary:
            lines += ["## In brief", "", row["summary"] or parsed.summary, ""]
        before = [s for s in path["steps"] if not s["is_target"]]
        if before:
            lines += ["## Learn first", ""] + [f"{i}. [[{s['title']}]] — {s['label']}" for i, s in enumerate(before, 1)]
            lines.append("")
        claims = [c for c in parsed.claims if (c.attrs.get("status") or "") not in ("outdated",)]
        if claims:
            lines += ["## Key points and how well they are supported", ""]
            lines += [f"- {c.text} — *{c.attrs.get('status') or 'your own statement'}*" for c in claims[:15]]
            lines.append("")
        links = []
        for index in graph.adjacency.get(row["id"], []):
            e = graph.edges[index]
            if e["kind"] == "relation" and e["rel"] not in ("mentions", "links_to"):
                src, dst = graph.nodes[e["source"]]["title"], graph.nodes[e["target"]]["title"]
                mark = "" if (e["status"] or "") in ("accepted", "user", "verified", "source-supported", "") \
                    else " *(proposed, unreviewed)*"
                links.append(f"- [[{src}]] {e['label']} [[{dst}]]{mark}")
        if links:
            lines += ["## How it connects", "", *links[:20], ""]
        open_q = [q.text for q in parsed.questions if not q.answered]
        if open_q:
            lines += ["## Still open", "", *[f"- {q}" for q in open_q], ""]
        mastery = self.mastery_of(row["id"])
        due = self.db.scalar("SELECT COUNT(*) FROM flashcards f JOIN notes d ON d.id = f.note_id WHERE "
                             "json_extract(d.frontmatter, '$.source_note') IN (?, ?) AND (f.due IS NULL OR f.due <= ?)",
                             (f"[[{row['title']}]]", row["title"], _today().isoformat()), 0)
        lines += ["## Check yourself", "", f"- Mastery indicator: {mastery['label']}. {mastery['basis']}",
                  f"- Flashcards to review now: {due}" if due else "- No flashcards due (make some from this note).",
                  "- Take a quiz on this note, or rate how well you know it.", ""]
        markdown = "\n".join(lines).rstrip() + "\n"
        out: dict[str, Any] = {"note_id": row["id"], "title": row["title"], "markdown": markdown,
                               "mastery": mastery, "path": path}
        if save:
            body = markdown.split("\n", 2)[2]  # without the H1, which the note gets from its title
            ref = self.app.notes.create(note_type="note", title=f"Study guide — {row['title']}",
                                        folder="06 - Academic/Study guides", body_prefix=body,
                                        frontmatter={"tags": ["study-guide"], "source_note": f"[[{row['title']}]]",
                                                     "domain": row["domain"]},
                                        privacy=row["privacy"], history="Study guide built from the vault (no AI)")
            out["saved"] = {"id": ref.id, "path": ref.path}
        return out

    # ================================================================================== overview
    def overview(self) -> dict:
        today = _today().isoformat()
        due = self.due_cards(limit=1)
        reviewed = self.db.scalar("SELECT COUNT(*) FROM learning_events WHERE kind = 'flashcard' AND ts >= ?",
                                  (today,), 0)
        days = [r["d"] for r in self.db.query("SELECT DISTINCT substr(ts, 1, 10) AS d FROM learning_events "
                                              "ORDER BY d DESC LIMIT 400")]
        streak, cursor = 0, _today()
        if days and days[0] != cursor.isoformat():
            cursor -= timedelta(days=1)  # today's session may not have happened yet
        for d in days:
            if d == cursor.isoformat():
                streak += 1
                cursor -= timedelta(days=1)
            elif d < cursor.isoformat():
                break
        quizzes = self.db.query("SELECT id, title, score, max_score, graded FROM quizzes WHERE status = 'graded' "
                                "ORDER BY graded DESC LIMIT 5")
        return {"cards": {"due": due["due"], "new": due["new"], "total": due["total"], "reviewed_today": reviewed,
                          "new_left_today": due["new_left_today"]},
                "streak_days": streak, "mastery": self.mastery(limit=0)["counts"],
                "gaps": self.gaps(limit=5)["notes"], "recent_quizzes": [dict(q) for q in quizzes]}
