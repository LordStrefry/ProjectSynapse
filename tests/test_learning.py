"""MENTOR's learning tools: spaced repetition in Obsidian's card format, quizzes, evidence-only mastery, paths."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from synapse_os.backup import STATE_TABLES
from synapse_os.db.database import DERIVED_TABLES
from synapse_os.knowledge.learning import LearningError, schedule
from synapse_os.server import create_app
from synapse_os.util import utcnow
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.test_graph import seed
from tests.test_server import BASE, CSRF, pair

TODAY = date(2026, 12, 10)


def test_schedule_is_sm2_like():
    assert schedule("good", None, None, TODAY) == (TODAY + timedelta(days=1), 1, 250)
    assert schedule("good", 1, 250, TODAY) == (TODAY + timedelta(days=2), 2, 250)
    assert schedule("good", 2, 250, TODAY) == (TODAY + timedelta(days=5), 5, 250)
    assert schedule("easy", None, None, TODAY) == (TODAY + timedelta(days=4), 4, 265)
    assert schedule("hard", 10, 250, TODAY) == (TODAY + timedelta(days=12), 12, 235)
    assert schedule("again", 30, 250, TODAY) == (TODAY, 1, 230), "forgotten: again today, then from the start"
    assert schedule("again", 30, 140, TODAY)[2] == 130, "ease never drops below 130%"
    assert schedule("easy", 30000, 300, TODAY)[1] == 36500
    with pytest.raises(LearningError):
        schedule("perfect", 1, 250, TODAY)


def deck_text(app, deck_id):
    return app.fs.read_text(app.notes.get_row(deck_id)["path"])


def test_cards_from_the_note_itself_and_reviews_written_back(app):
    seed(app)
    made = app.learning.make_cards("Dengue")
    assert made["added"] == 3 and made["ai"] is None
    text = deck_text(app, made["deck"])
    deck = parse_note(text)
    assert deck.frontmatter["type"] == "deck" and "flashcards" in deck.frontmatter["tags"]
    assert deck.frontmatter["source_note"] == "[[Dengue]]"
    assert app.notes.get_row(made["deck"])["path"].startswith("06 - Academic/Flashcards/")
    cards = {c.front: c.back for c in deck.flashcards}
    assert cards == {"What is Dengue?": "Dengue is a mosquito-borne viral infection.",
                     "Dengue is transmitted by …?": "Aedes aegypti",
                     "Dengue virus causes …?": "Dengue"}
    # Not carded: the AI-generated claim (unchecked), the rejected and the "contradicts" relationships.
    assert "serotypes" not in text and "prevents" not in text

    due = app.learning.due_cards()
    assert due["new"] == 3 and len(due["cards"]) == 3 and all(c["state"] == "new" for c in due["cards"])
    first = due["cards"][0]
    out = app.learning.review_card(first["id"], "good")
    tomorrow = (utcnow().date() + timedelta(days=1)).isoformat()
    assert out == {"card": first["id"], "grade": "good", "due": tomorrow, "interval": 1, "ease": 250,
                   "concept": app.notes.find_by_name("Dengue")["id"]}
    assert f"{first['front']}::{first['back']} <!--SR:!{tomorrow},1,250-->" in deck_text(app, made["deck"])
    assert app.learning.due_cards()["new"] == 2
    later = app.learning.due_cards(today=utcnow().date() + timedelta(days=1))
    assert [c["id"] for c in later["cards"] if c["state"] == "due"] == [first["id"]]
    # A second review uses the schedule stored in the note.
    assert app.learning.review_card(first["id"], "good", today=utcnow().date() + timedelta(days=1))["interval"] == 2

    assert app.learning.make_cards("Dengue")["added"] == 0, "cards already in the deck are not repeated"
    with pytest.raises(LearningError):
        app.learning.make_cards(made["deck"])
    # A card edited in Obsidian after it was listed: the review is refused instead of writing to the wrong line.
    path = app.notes.get_row(made["deck"])["path"]
    write_note(app, path, deck_text(app, made["deck"]).replace("What is Dengue?", "Define dengue"))
    with pytest.raises(LookupError):
        app.learning.review_card(next(c["id"] for c in due["cards"] if c["front"] == "What is Dengue?"), "easy")


def test_ai_cards_are_checked_against_the_note(app, monkeypatch):
    seed(app)
    requests = []

    def fake_complete(req):
        requests.append(req)
        return SimpleNamespace(provider="ollama", provider_label="Local model (Ollama)", model="llama3.2",
                               external=False, text="", data={"cards": [
                                   {"front": "Which mosquito carries dengue?", "back": "Aedes aegypti, the main vector."},
                                   {"front": "How many dengue serotypes are there?", "back": "There are 12 serotypes."},
                                   {"front": "What explains gluon confinement?", "back": "Quantum chromodynamics theory"},
                                   {"front": "What is Dengue?", "back": "A mosquito-borne viral infection."}]})

    monkeypatch.setattr(app.ai, "complete", fake_complete)
    made = app.learning.make_cards("Dengue", use_ai=True)
    assert made["from_note"] == 3 and made["suggested_by_ai"] == 1
    assert made["ai"] == "Local model (Ollama) · llama3.2"
    assert made["note"] == "2 suggested card(s) were discarded because they went beyond the note"
    text = deck_text(app, made["deck"])
    assert "## Cards suggested by AI (Local model (Ollama) · llama3.2) — check them before relying on them" in text
    assert "Which mosquito carries dengue?::Aedes aegypti, the main vector." in text
    assert "12 serotypes" not in text and "chromodynamics" not in text
    assert requests[0].allow_external is True and requests[0].privacy == "personal"

    write_note(app, "07 - Personal/Diary.md", "---\ntype: concept\nprivacy: private\n---\n# Diary\n\n"
                                               "Private reflections about my thesis progress and plans.\n")
    app.indexer.full_scan()
    app.learning.make_cards("Diary", use_ai=True)
    assert requests[-1].allow_external is False, "a private note is only shown to a local model"


def test_without_a_model_cards_still_come_from_structure(app):
    seed(app)
    made = app.learning.make_cards("Dengue", use_ai=True)  # no model is configured in tests
    assert made["from_note"] == 3 and made["suggested_by_ai"] == 0
    assert made["note"].startswith("no language model is available")


def test_quiz_answer_key_stays_local_and_mastery_needs_evidence(app):
    seed(app)
    dengue = app.notes.find_by_name("Dengue")["id"]
    assert app.learning.mastery_of(dengue)["level"] == "none"
    assert "Reading a note is never counted" in app.learning.mastery_of(dengue)["basis"]

    quiz = app.learning.create_quiz(notes=["Dengue", "Wolbachia", "Aedes aegypti", "Flaviviridae"], count=4)
    assert quiz["status"] == "open" and len(quiz["questions"]) >= 3
    assert all("answer" not in q and "explanation" not in q for q in quiz["questions"])
    stored = {q["id"]: q for q in __import__("json").loads(
        app.db.scalar("SELECT questions FROM quizzes WHERE id = ?", (quiz["id"],)))}
    for q in stored.values():
        answer = q["options"][q["answer"]]
        if q["type"] == "definition":
            assert answer.lower() not in q["prompt"].lower(), "the summary is shown with the note's name hidden"
        else:  # the answer key is the recorded target of that relationship
            assert q["type"] == "relation" and f"→ {answer} (" in q["explanation"]
        assert len(q["options"]) == len(set(q["options"])) >= 3
    ids = sorted(stored)
    answers = {ids[0]: stored[ids[0]]["answer"], ids[1]: (stored[ids[1]]["answer"] + 1) % len(stored[ids[1]]["options"])}
    with pytest.raises(LearningError):
        app.learning.answer_quiz(quiz["id"], {"q99": 0})
    with pytest.raises(LearningError):
        app.learning.answer_quiz(quiz["id"], {ids[0]: 7})
    graded = app.learning.answer_quiz(quiz["id"], answers)
    assert graded["score"] == 1 and graded["answered"] == 2 and graded["questions"] == len(stored)
    assert [r["correct"] for r in graded["results"] if r["answered"]] == [True, False]
    assert all("explanation" in r for r in graded["results"])
    with pytest.raises(LearningError, match="already"):
        app.learning.answer_quiz(quiz["id"], answers)
    shown = app.learning.get_quiz(quiz["id"])
    assert shown["status"] == "graded" and all("answer" in q for q in shown["questions"])
    events = app.db.query("SELECT note_id, score FROM learning_events WHERE kind = 'quiz'")
    assert len(events) == 2 and {e["note_id"] for e in events} == {stored[ids[0]]["note_id"], stored[ids[1]]["note_id"]}

    # Mastery (on a note the quiz did not touch): a self-assessment alone is "too little evidence"; recall decides.
    extremophiles = app.notes.find_by_name("Extremophiles")["id"]
    assert app.learning.self_assess("Extremophiles", 5)["level"] == "thin"
    for _ in range(3):
        app.learning._record("quiz", extremophiles, score=1, max_score=1, detail={})
    strong = app.learning.mastery_of(extremophiles)
    assert strong["level"] == "strong" and strong["evidence"] == {"self-assessment": 1, "quiz": 3}
    assert "3 quiz answer(s), 1 self-assessment(s)" in strong["basis"]
    assert not any(g["title"] == "Extremophiles" for g in app.learning.gaps(limit=50)["notes"])
    for _ in range(4):
        app.learning._record("flashcard", extremophiles, score=0, max_score=3, detail={})
    weak = app.learning.mastery_of(extremophiles)
    assert weak["level"] == "weak" and weak["score"] == pytest.approx(3.5 / 7.5, abs=0.01)
    assert any(g["title"] == "Extremophiles" for g in app.learning.gaps(limit=50)["notes"])
    with pytest.raises(LearningError):
        app.learning.self_assess("Extremophiles", 9)


def test_learning_path_follows_prerequisites(app):
    k = "06 - Academic"
    for title, rels in [("Algebra", ["prerequisite_for:: [[Statistics basics]]"]),
                        ("Statistics basics", ["prerequisite_for:: [[Regression]]"]),
                        ("Regression", ["prerequisite_for:: [[Causal inference]]"]),
                        ("Causal inference", ["requires:: [[DAGs]]"]),
                        ("DAGs", []), ("Poetry", [])]:
        body = "\n## Relationships\n\n" + "\n".join(f"- {r}" for r in rels) + "\n" if rels else ""
        write_note(app, f"{k}/{title}.md", f"---\ntype: concept\n---\n# {title}\n\nAbout {title.lower()} in depth.\n{body}")
    app.indexer.full_scan()
    path = app.learning.learning_path("Causal inference")
    order = [s["title"] for s in path["steps"]]
    assert order.index("Algebra") < order.index("Statistics basics") < order.index("Regression") \
        < order.index("Causal inference")
    assert order.index("DAGs") < order.index("Causal inference"), "“requires” is read as a prerequisite"
    assert path["steps"][-1]["is_target"] and "Poetry" not in order
    # A cycle in the notes does not break the path.
    write_note(app, f"{k}/Regression.md", "---\ntype: concept\n---\n# Regression\n\nLinear models.\n\n## Relationships\n\n"
                                          "- prerequisite_for:: [[Causal inference]]\n- prerequisite_for:: [[Algebra]]\n")
    app.indexer.full_scan()
    assert len(app.learning.learning_path("Causal inference")["steps"]) == 5
    lonely = app.learning.learning_path("Poetry")
    assert [s["title"] for s in lonely["steps"]] == ["Poetry"] and "No prerequisites" in lonely["note"]

    guide = app.learning.study_guide("Causal inference", save=True)
    assert "## Learn first" in guide["markdown"] and "[[DAGs]]" in guide["markdown"]
    assert "Mastery indicator: not assessed" in guide["markdown"]
    saved = app.fs.read_text(guide["saved"]["path"])
    assert guide["saved"]["path"].startswith("06 - Academic/Study guides/") and "## Learn first" in saved


def test_every_table_is_backed_up_or_deliberately_excluded(app):
    tables = {r["name"] for r in app.db.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                                              "'sqlite_%' AND name NOT LIKE '%_fts_%'")}
    excluded = {"messages_fts": "rebuilt from messages", "embedding_cache": "cache", "http_cache": "cache",
                "devices": "pairings must not come back", "pairing_codes": "short-lived", "jobs": "transient",
                "meta": "rebuilt"}
    unclassified = tables - set(DERIVED_TABLES) - set(STATE_TABLES) - set(excluded)
    assert not unclassified, f"decide whether backups include: {sorted(unclassified)}"


@pytest.fixture()
def api(app, tmp_path):
    with TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE) as client:
        yield client


def test_learning_over_the_api(app, api):
    seed(app)
    reader = {**pair(api, scopes=["read"], name="Phone"), **CSRF}
    writer = {**pair(api, scopes=["read", "write"], name="Laptop"), **CSRF}

    assert api.post("/api/learning/decks", json={"note": "Dengue"}, headers=reader).status_code == 403
    r = api.post("/api/learning/decks", json={"note": "Dengue", "use_ai": True}, headers=writer)
    assert r.status_code == 403 and "ask" in r.json()["error"]
    deck = api.post("/api/learning/decks", json={"note": "Dengue"}, headers=writer).json()
    assert deck["added"] == 3
    assert api.post("/api/learning/decks", json={"note": "Nothing"}, headers=writer).status_code == 404

    due = api.get("/api/learning/due", headers=reader).json()
    card = due["cards"][0]["id"]
    assert api.post(f"/api/learning/cards/{card}/review", json={"grade": "meh"}, headers=writer).status_code == 422
    assert api.post(f"/api/learning/cards/{card}/review", json={"grade": "easy"}, headers=reader).status_code == 403
    assert api.post(f"/api/learning/cards/{card}/review", json={"grade": "easy"}, headers=writer).json()["interval"] == 4

    quiz = api.post("/api/learning/quizzes", json={"notes": ["Dengue", "Wolbachia", "Aedes aegypti"], "count": 3},
                    headers=writer).json()
    assert all("answer" not in q for q in api.get(f"/api/learning/quizzes/{quiz['id']}", headers=reader)
               .json()["questions"])
    first = quiz["questions"][0]["id"]
    assert api.post(f"/api/learning/quizzes/{quiz['id']}/answers", json={"answers": {first: 0}},
                    headers=writer).status_code == 200
    again = api.post(f"/api/learning/quizzes/{quiz['id']}/answers", json={"answers": {first: 0}}, headers=writer)
    assert again.status_code == 409

    assert api.post("/api/learning/self-assessment", json={"note": "Dengue", "level": 4},
                    headers=writer).json()["level"] in ("thin", "weak", "developing", "strong")
    assert api.get("/api/learning/mastery", params={"note": "Dengue"}, headers=reader).json()["title"] == "Dengue"
    assert api.get("/api/learning/mastery", headers=reader).json()["notes"]
    assert api.get("/api/learning/gaps", headers=reader).json()["notes"]
    assert api.get("/api/learning/path/Dengue", headers=reader).json()["target"]["title"] == "Dengue"
    assert "Study guide: Dengue" in api.get("/api/learning/guide/Dengue", headers=reader).json()["markdown"]
    assert api.post("/api/learning/guide/Dengue", headers=reader).status_code == 403
    assert api.post("/api/learning/guide/Dengue", headers=writer).json()["saved"]["path"].endswith(".md")
    overview = api.get("/api/learning/overview", headers=reader).json()
    assert overview["cards"]["reviewed_today"] == 1 and overview["streak_days"] == 1
