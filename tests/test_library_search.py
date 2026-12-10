"""Imported books in search and in answers: a hit is a page, named as printed, and the usual privacy rules apply."""

from pathlib import Path

import pytest

from synapse_os.library.importer import Import
from synapse_os.nocturne.gates import Reading
from synapse_os.nocturne.runner import Deferred
from tests.books import default_text, make_pdf

IDLE = Reading(cpu_percent=5.0, memory_percent=20.0, on_battery=False, battery_percent=None, idle_seconds=None,
               fullscreen=None, gpu=[])


@pytest.fixture()
def lib(app):
    app.config.library.in_process = True
    app.config.library.pages_per_step = 10
    app.nocturne.sensors.read = lambda fresh=False: IDLE
    return app.library


def import_book(app, lib, path):
    doc_id = lib.add_file(path)["doc"]["id"]
    app.nocturne.run_pending(queues=("ingest",))
    return lib.get(doc_id)


def long_pages(i, label):
    """Pages of about 3,500 characters whose useful sentence is at the end, so an excerpt must find it."""
    filler = [f"Filler sentence number {j} says nothing in particular about the subject." for j in range(45)]
    return filler + [f"The key finding is that dengue antibody enhancement matters (token zeta{i:04d})."]


def with_a_social_security_number(i, label):
    lines = default_text(i, label)
    if i == 12:
        lines.append("Patient SSN 123-45-6789 was recorded.")
    return lines


def test_searching_finds_the_page_of_an_imported_book(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=60))
    result = app.search.search("zeta0042")
    top = result["results"][0]
    assert top["id"] == book["note_id"] and top["type"] == "source"
    reason = next(r for r in top["reasons"] if r["kind"] == "library")
    assert reason["pages"] == ["p. 39 (PDF page 43)"] and reason["matched"] == ["zeta0042"]
    assert top["pages"][0]["section"] == "2.2 Second section"
    assert top["passage_heading"] == "p. 39 (PDF page 43) · 2.2 Second section"
    assert "zeta0042" in top["snippet"].replace("\x02", "").replace("\x03", "")
    assert app.search.search_everything("zeta0042")["notes"]["results"][0]["id"] == book["note_id"]


def test_a_search_for_words_on_several_pages_lists_them_best_first(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=60))
    top = app.search.search("topic3")["results"][0]
    assert top["id"] == book["note_id"] and 1 < len(top["pages"]) <= 5
    assert all(p["page_name"] for p in top["pages"])


def test_a_half_imported_book_can_already_be_searched(app, lib, tmp_path, monkeypatch):
    doc_id = lib.add_file(make_pdf(tmp_path / "bio.pdf", pages=40))["doc"]["id"]
    original = Import.check_disk
    calls = {"n": 0}

    def stops_after_two_batches(self):
        calls["n"] += 1
        if calls["n"] > 2:
            raise Deferred("stopped for the test", minutes=60)
        return original(self)

    monkeypatch.setattr(Import, "check_disk", stops_after_two_batches)
    app.nocturne.run_pending(queues=("ingest",))
    assert lib.store.doc(doc_id)["next_page"] == 20
    assert app.search.search("zeta0005")["results"] and app.search.search("zeta0035")["results"] == []


def test_the_notes_filters_apply_to_the_book(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=60))
    assert app.search.search("zeta0042 type:concept")["results"] == []
    assert app.search.search("zeta0042 type:source")["results"][0]["id"] == book["note_id"]
    assert app.search.search("zeta0042 privacy:restricted")["results"] == []


def test_a_restricted_book_is_not_offered_to_an_external_provider(app, lib, tmp_path):
    doc_id = lib.add_file(make_pdf(tmp_path / "cases.pdf", pages=40, text=with_a_social_security_number))["doc"]["id"]
    app.nocturne.run_pending(queues=("ingest",))
    lib.action(doc_id, "approve")
    app.nocturne.run_pending(queues=("ingest",))
    book = lib.get(doc_id)
    assert book["privacy"] == "restricted"
    assert app.search.search("zeta0012")["results"][0]["id"] == book["note_id"]  # your own search sees it
    assert app.search.search("zeta0012", privacy_max="private")["results"] == []
    bundle = app.search.retrieve("zeta0012", privacy_max="private")
    assert book["note_id"] not in [n["id"] for n in bundle["notes"]]


def test_the_book_note_decides_even_when_the_books_own_class_is_lower(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    assert app.search.search("zeta0012", privacy_max="private")["results"]  # a personal book: fine
    app.notes.set_frontmatter(book["note_id"], {"privacy": "restricted"}, history="made restricted in Obsidian")
    assert app.search.search("zeta0012", privacy_max="private")["results"] == []


def test_searching_never_creates_the_library(app):
    assert app.search.search("anything at all")["results"] == []
    assert not (app.paths.library_dir / "library.db").exists()


def test_a_removed_book_is_no_longer_found(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    assert app.search.search("zeta0012")["results"]
    lib.remove(book["id"])
    assert app.search.search("zeta0012")["results"] == []


def test_retrieval_for_an_answer_cuts_each_page_to_the_part_that_matches(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=60, text=long_pages))
    note = next(n for n in app.search.retrieve("dengue antibody enhancement zeta0042")["notes"]
                if n["id"] == book["note_id"])
    passage = note["passages"][0]
    assert passage["page_name"] == "p. 39 (PDF page 43)" and passage["section"] == "2.2 Second section"
    assert len(passage["text"]) < 1000
    assert "The key finding is that dengue antibody enhancement matters" in passage["text"]
    assert passage["text"].startswith("… ")  # the start of the page was left out


def test_an_answer_names_the_page_it_quotes(app, lib, tmp_path):
    book = import_book(app, lib, make_pdf(tmp_path / "bio.pdf", pages=60, text=long_pages))
    res = app.assistant.ask("What is the key finding about dengue antibody enhancement? zeta0042", research=False)
    assert res["provider"]["provider"] == "extractive"
    assert "[N1] (p. 39 (PDF page 43))" in res["answer"] and "key finding" in res["answer"]
    assert 1 in res["citations"]["notes"] and res["citations"]["removed"] == []
    used = res["notes_used"][0]
    assert used["id"] == book["note_id"] and used["pages"][0] == "p. 39 (PDF page 43)"
    vault_text = (Path(app.config.vault.path) / res["knowledge"]["conversation_note"]["path"]).read_text("utf-8")
    assert "p. 39 (PDF page 43)" in vault_text  # and the saved conversation note keeps the page


def test_book_scope_excludes_other_books_and_conversation_history(app, lib, tmp_path, monkeypatch):
    from synapse_os.ai import AIResult
    from tests.conftest import write_note

    book = import_book(app, lib, make_pdf(tmp_path / "selected.pdf", pages=60))
    other = make_pdf(tmp_path / "other.pdf", pages=60, title="Other Book",
                     text=lambda i, _label: ["Other book distractor sentence about zeta0042."])
    import_book(app, lib, other)
    write_note(app, "01 - Knowledge/Distractor.md",
               "---\ntype: concept\n---\n# Distractor\n\nVault distractor about zeta0042.")
    app.refresh_index()
    history = app.assistant.conversations.create()
    app.assistant.conversations.add_message(history["id"], "assistant", "Prior answer distractor about zeta0042.")

    def simulate(req, **_):
        prompt = req.messages[0].content
        assert "This page discusses topic0 and the token zeta0042." in prompt
        assert "Other book distractor" not in prompt
        assert "Vault distractor" not in prompt
        assert "Prior answer distractor" not in prompt
        assert not req.allow_external
        return AIResult(text="Claim from an invented page [N99].", provider="ollama", provider_label="Fake Ollama")

    monkeypatch.setattr(app.ai, "complete", simulate)
    answer = app.cortex.ask("zeta0042", book_id=book["id"], research=True, reasoning="deep",
                            conversation_id=history["id"], allow_external_ai=True)
    assert answer["private"] and not answer["research"]["performed"]
    assert answer["provider"]["provider"] == "extractive"
    assert "invented page" not in answer["answer"]
    assert answer["book_passages"][0]["page_name"] == "p. 39 (PDF page 43)"
    assert answer["book_passages"][0]["page"] == 42
    assert answer["book_passages"][0]["n"] == 1
    assert answer["book_passages"][0]["doc_id"] == book["id"]
    assert app.db.scalar("SELECT COUNT(*) FROM conversations") == 1

    missing = app.cortex.ask("nonexistentxyz", book_id=book["id"])
    assert missing["answer"] == "I found no matching passages in the selected book."
    assert missing["book_passages"] == []
