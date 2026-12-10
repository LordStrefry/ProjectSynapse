"""MENTOR's learning tools: flashcards, quizzes, mastery indicators, gaps, study paths and guides."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...knowledge.learning import GRADES
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api/learning", tags=["learning"])
ai_limiter = RateLimiter(limit=10, window=60.0)


def _call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, f"Not found: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(409 if "already" in str(exc) else 400, str(exc)) from exc


@router.get("/overview")
def overview(app=Depends(core), dev: Device = Depends(require("read"))):
    return app.learning.overview()


@router.get("/due")
def due(app=Depends(core), dev: Device = Depends(require("read")), deck: str | None = Query(default=None, max_length=200),
        limit: int = Query(default=50, ge=1, le=500)):
    """Flashcards to review now (due and overdue first, then a few new ones)."""
    return _call(app.learning.due_cards, limit=limit, deck=deck)


class ReviewBody(BaseModel):
    grade: str = Field(pattern="^(" + "|".join(GRADES) + ")$")


@router.post("/cards/{card_id}/review")
def review(card_id: str, body: ReviewBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Record how well you recalled a card; its next review date is written into the deck note."""
    return _call(app.learning.review_card, card_id, body.grade)


class DeckBody(BaseModel):
    note: str = Field(min_length=1, max_length=200)
    count: int = Field(default=12, ge=1, le=50)
    use_ai: bool = False


@router.post("/decks")
def make_deck(body: DeckBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """Make flashcards from a note. With use_ai, a language model may suggest more (needs the "ask" permission)."""
    if body.use_ai:
        if not dev.allows("ask"):
            raise HTTPException(403, "Suggesting cards with a language model needs the “ask” permission.")
        ai_limiter.check(dev.id)
    return _call(app.learning.make_cards, body.note, count=body.count, use_ai=body.use_ai)


class QuizBody(BaseModel):
    notes: list[str] | None = Field(default=None, max_length=50)
    domain: str | None = Field(default=None, max_length=80)
    count: int = Field(default=6, ge=1, le=30)
    use_ai: bool = False


@router.post("/quizzes")
def make_quiz(body: QuizBody, app=Depends(core), dev: Device = Depends(require("write"))):
    """A multiple-choice quiz. The answers stay on this computer until you submit yours."""
    if body.use_ai:
        if not dev.allows("ask"):
            raise HTTPException(403, "Questions written by a language model need the “ask” permission.")
        ai_limiter.check(dev.id)
    return _call(app.learning.create_quiz, notes=body.notes, domain=body.domain, count=body.count,
                 use_ai=body.use_ai)


@router.get("/quizzes/{quiz_id}")
def get_quiz(quiz_id: str, app=Depends(core), dev: Device = Depends(require("read"))):
    return _call(app.learning.get_quiz, quiz_id)


class AnswersBody(BaseModel):
    answers: dict[str, int] = Field(max_length=100)


@router.post("/quizzes/{quiz_id}/answers")
def answer_quiz(quiz_id: str, body: AnswersBody, app=Depends(core), dev: Device = Depends(require("write"))):
    return _call(app.learning.answer_quiz, quiz_id, body.answers)


class SelfAssessment(BaseModel):
    note: str = Field(min_length=1, max_length=200)
    level: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=500)


@router.post("/self-assessment")
def self_assess(body: SelfAssessment, app=Depends(core), dev: Device = Depends(require("write"))):
    """How well you think you know something (1-5). Counts for less than recall in the mastery indicator."""
    return _call(app.learning.self_assess, body.note, body.level, body.comment)


@router.get("/mastery")
def mastery(app=Depends(core), dev: Device = Depends(require("read")), note: str | None = None,
            domain: str | None = None, limit: int = Query(default=200, ge=0, le=2000)):
    if note:
        return _call(app.learning.mastery_of, note)
    return app.learning.mastery(domain=domain, limit=limit)


@router.get("/gaps")
def gaps(app=Depends(core), dev: Device = Depends(require("read")), limit: int = Query(default=20, ge=1, le=200)):
    return app.learning.gaps(limit=limit)


@router.get("/path/{note}")
def path(note: str, app=Depends(core), dev: Device = Depends(require("read"))):
    return _call(app.learning.learning_path, note)


@router.get("/guide/{note}")
def guide(note: str, app=Depends(core), dev: Device = Depends(require("read"))):
    return _call(app.learning.study_guide, note)


@router.post("/guide/{note}")
def save_guide(note: str, app=Depends(core), dev: Device = Depends(require("write"))):
    """Save the study guide as a note in "06 - Academic/Study guides"."""
    return _call(app.learning.study_guide, note, save=True)
