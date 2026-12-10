"""The document library end to end: a book goes in through the import queue and comes out searchable by page.

These tests run the real importer inside NOCTURNE's "ingest" queue (pages are read in this process for speed; one
test uses the real separate reader process). Books are generated on the fly by ``tests/books.py``."""

import hashlib
import shutil
import threading
import time
from types import SimpleNamespace

import pytest

from synapse_os.library import importer
from synapse_os.library.importer import Import
from synapse_os.library.service import GB, LibraryError
from synapse_os.nocturne.gates import Reading
from synapse_os.nocturne.runner import Deferred
from tests.books import default_text, make_epub, make_pdf

IDLE = Reading(cpu_percent=5.0, memory_percent=20.0, on_battery=False, battery_percent=None, idle_seconds=None,
               fullscreen=None, gpu=[])
GAME = Reading(cpu_percent=5.0, memory_percent=20.0, on_battery=False, fullscreen=True,
               fullscreen_detail="a full-screen game", gpu=[])


@pytest.fixture()
def lib(app):
    cfg = app.config.library
    cfg.in_process = True      # pages are read in this process: fast, and the tests can look inside
    cfg.pages_per_step = 10    # a 40-page book is four batches
    app.nocturne.sensors.read = lambda fresh=False: IDLE
    return app.library


@pytest.fixture()
def batches(monkeypatch):
    """Every batch the importer reads, as (first page, end page), whichever run it was in."""
    seen = []
    original = Import.screen

    def screen(self, batch, start):
        seen.append((start, start + len(batch)))
        return original(self, batch, start)

    monkeypatch.setattr(Import, "screen", screen)
    return seen


def add(lib, path, **kw):
    res = lib.add_file(path, **kw)
    assert not res["duplicate"], res["message"]
    return res["doc"]["id"]


def run(app):
    return app.nocturne.run_pending(queues=("ingest",))


def states(app):
    return [r["state"] for r in run(app)]


def task_of(lib, doc_id):
    return lib.app.nocturne.store.require(lib.store.doc(doc_id)["task_id"])


def make_due(app, task_id):
    app.nocturne.store.update(task_id, next_attempt=None)


def review_kinds(app):
    return [r["kind"] for r in app.db.query("SELECT kind FROM review_items WHERE status = 'open'")]


def stop_after(monkeypatch, count):
    """The import stops (as if the disk filled or a game started) when it is about to read batch ``count + 1``.
    Returns a function that lets it go on."""
    calls = {"n": 0}
    original = Import.check_disk

    def check(self):
        calls["n"] += 1
        if calls["n"] > count:
            raise Deferred("the test stopped the import", minutes=60)
        return original(self)

    monkeypatch.setattr(Import, "check_disk", check)
    return lambda: monkeypatch.setattr(Import, "check_disk", original)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------------ a whole book
def test_a_book_is_imported_with_its_note_and_page_numbers(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "bio.pdf", pages=60)
    added = lib.add_file(pdf)
    assert added["duplicate"] is False and added["doc"]["state"] == "queued"
    assert added["doc"]["queue_position"] == 1
    doc_id = added["doc"]["id"]

    assert states(app) == ["completed"]
    book = lib.get(doc_id)
    assert book["state"] == "done" and book["progress"] == 1.0
    assert (book["pages"], book["pages_read"], book["passages"]) == (60, 60, 60)
    assert book["pages_failed"] == 0 and book["pages_empty"] == 0
    assert book["title"] == "A Test Book of Biology" and book["authors"] == ["Ada Example", "Ben Sample"]
    assert "not stated in the file" in book["citation"]  # the year and publisher are missing, and it says so

    # a hit names the page as printed in the book (the front matter is numbered in roman numerals)
    hits = lib.search('"zeta0042"')
    assert len(hits) == 1
    hit = hits[0]
    assert hit["page_name"] == "p. 39 (PDF page 43)" and hit["section"] == "2.2 Second section"
    assert hit["doc_id"] == doc_id and hit["note_id"] == book["note_id"]
    assert lib.page(doc_id, 43)["name"] == "p. 39 (PDF page 43)"
    assert lib.page(doc_id, 2)["label"] == "ii"

    row, text, _ = app.notes.read(book["note_id"])
    assert row["type"] == "source" and row["privacy"] == app.config.privacy.default_document_privacy
    for heading in ("## Book", "## How to cite", "## Contents", "## Import"):
        assert heading in text
    assert "Chapter 1: Topic 1" in text and "(PDF 5–24)" in text
    assert "zeta0042" not in text  # the book's own text stays out of the vault
    registered = app.db.one("SELECT * FROM ingested_files WHERE stored_path = ?", (f"libdoc:{doc_id}",))
    assert registered["sha256"] == lib.store.doc(doc_id)["sha256"] and registered["note_id"] == book["note_id"]


def test_progress_events_carry_the_pages_read_and_an_estimate(app, lib, tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(lib, "publish", lambda kind, data, throttle=0.0: events.append((kind, dict(data))))
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    run(app)
    progress = [d for kind, d in events if kind == "library.progress"]
    assert [d["read"] for d in progress] == [10, 20, 30, 40] and {d["pages"] for d in progress} == {40}
    assert all(d["eta_seconds"] is not None for d in progress) and progress[-1]["eta_seconds"] == 0
    assert events[0][0] == "library.added" and events[-1] == ("library.done", {
        "id": doc_id, "state": "done", "title": "A Test Book of Biology", "pages": 40})


def test_a_book_is_read_by_the_separate_reader_process(app, lib, tmp_path):
    app.config.library.in_process = False
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=30))
    assert states(app) == ["completed"]
    assert lib.get(doc_id)["state"] == "done" and lib.get(doc_id)["passages"] == 30
    reader = task_of(lib, doc_id)["checkpoint"]["reader"]
    assert reader["restarts"] == 0 and reader["peak_mb"] > 0  # a real second process was measured


# ------------------------------------------------------------------------------------------------ interruptions
def test_a_stopped_import_continues_at_the_next_page(app, lib, tmp_path, monkeypatch, batches):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    resume = stop_after(monkeypatch, 2)
    assert states(app) == ["deferred"]

    stored = lib.store.doc(doc_id)
    assert (stored["next_page"], stored["passages"], stored["status"]) == (20, 20, "reading")
    view = lib.get(doc_id)
    assert view["state"] == "waiting" and view["progress"] == 0.5 and view["message"].startswith("Waiting:")
    assert lib.search('"zeta0005"') and not lib.search('"zeta0035"')  # what was read can already be searched
    assert run(app) == []  # not due yet

    resume()
    make_due(app, view["task_id"])
    assert states(app) == ["completed"]
    assert batches == [(0, 10), (10, 20), (20, 30), (30, 40)]  # nothing read twice, nothing skipped
    assert lib.store.stats()["passages"] == 40 and lib.get(doc_id)["state"] == "done"
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == 1


def test_a_power_cut_between_batches_loses_nothing(app, lib, tmp_path, monkeypatch, batches):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    original = Import.screen
    calls = {"n": 0}

    def dies_on_the_third(self, batch, start):
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt  # the process is killed here: nothing after this line runs
        return original(self, batch, start)

    monkeypatch.setattr(Import, "screen", dies_on_the_third)
    with pytest.raises(KeyboardInterrupt):
        run(app)
    assert lib.store.doc(doc_id)["next_page"] == 20
    assert task_of(lib, doc_id)["lease_owner"] is not None  # still "running" as far as the queue knows

    # SYNAPSE starts again: the process that held the task is gone, so the queue resumes it
    monkeypatch.setattr(Import, "screen", original)
    app.nocturne.owner_alive = lambda owner: False
    assert states(app) == ["completed"]
    # The batch that was being read when the power went was read again from its first page; no page before it was
    # read twice, and none was skipped.
    assert batches == [(0, 10), (10, 20), (20, 30), (30, 40)]
    assert lib.store.stats()["passages"] == 40
    assert lib.get(doc_id)["state"] == "done" and task_of(lib, doc_id)["interruptions"] == 0


def test_repeated_interruptions_do_not_fail_an_import_that_keeps_making_progress(app, lib, tmp_path, monkeypatch):
    """A laptop that is shut down every night must still finish a long book."""
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=60))
    original = Import.screen
    app.nocturne.owner_alive = lambda owner: False
    for _ in range(4):  # more than the three stops that fail a task making no progress
        calls = {"n": 0}

        def dies_on_the_second(self, batch, start, calls=calls):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
            return original(self, batch, start)

        monkeypatch.setattr(Import, "screen", dies_on_the_second)
        with pytest.raises(KeyboardInterrupt):
            run(app)
    monkeypatch.setattr(Import, "screen", original)
    assert states(app) == ["completed"]
    assert lib.get(doc_id)["state"] == "done" and lib.store.stats()["passages"] == 60


def test_an_import_that_keeps_crashing_without_progress_still_fails(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=30))

    def always(self, batch, start):
        raise KeyboardInterrupt

    monkeypatch.setattr(Import, "screen", always)
    app.nocturne.owner_alive = lambda owner: False
    for _ in range(3):  # it dies, is resumed, dies, is resumed, dies ...
        with pytest.raises(KeyboardInterrupt):
            run(app)
    assert states(app) == []  # ... and the next recovery gives up instead of crashing SYNAPSE a fourth time
    task = task_of(lib, doc_id)
    assert task["state"] == "failed" and "stopped three times" in task["message"]
    assert lib.get(doc_id)["state"] == "failed"


def test_a_transient_error_is_retried_from_the_saved_page(app, lib, tmp_path, monkeypatch, batches):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    original = Import.screen
    calls = {"n": 0}

    def flaky(self, batch, start):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("the disk hiccuped")
        return original(self, batch, start)

    monkeypatch.setattr(Import, "screen", flaky)
    assert states(app) == ["queued"]  # a failed attempt goes back to the queue with a delay
    task = task_of(lib, doc_id)
    assert task["attempts"] == 1 and "disk hiccuped" in task["last_error"]
    assert lib.get(doc_id)["state"] == "waiting" and lib.store.doc(doc_id)["next_page"] == 20
    make_due(app, task["id"])
    assert states(app) == ["completed"]
    assert lib.store.stats()["passages"] == 40 and lib.get(doc_id)["state"] == "done"


def test_pause_resume_and_cancel_keep_the_pages_already_read(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    lib.action(doc_id, "pause")
    assert lib.get(doc_id)["state"] == "paused" and run(app) == []
    lib.action(doc_id, "resume")
    resume = stop_after(monkeypatch, 1)
    assert states(app) == ["deferred"] and lib.store.doc(doc_id)["next_page"] == 10

    assert lib.action(doc_id, "cancel")["state"] == "cancelled"
    assert lib.store.doc(doc_id)["next_page"] == 10 and run(app) == []
    assert lib.search('"zeta0003"') == []  # a cancelled book is not searched (its pages are kept for a retry)

    resume()
    lib.action(doc_id, "retry")
    assert lib.get(doc_id)["state"] in ("waiting", "queued")
    assert states(app) == ["completed"] and lib.get(doc_id)["state"] == "done"
    assert lib.store.stats()["passages"] == 40


def test_recover_gives_an_orphaned_import_a_new_task_but_not_a_cancelled_one(app, lib, tmp_path):
    a = add(lib, make_pdf(tmp_path / "a.pdf", pages=20))
    b = add(lib, make_pdf(tmp_path / "b.pdf", pages=21))
    assert lib.action(b, "cancel")["state"] == "cancelled"
    old = lib.store.doc(a)["task_id"]
    app.db.execute("DELETE FROM research_tasks WHERE id = ?", (old,))  # the queue lost the task
    assert lib.recover() == [a]
    assert lib.store.doc(a)["task_id"] != old
    assert states(app) == ["completed"]
    assert lib.get(a)["state"] == "done" and lib.get(b)["state"] == "cancelled"


# ------------------------------------------------------------------------------------------------ duplicates
def test_the_same_book_is_not_stored_twice(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "bio.pdf", pages=30)
    doc_id = add(lib, pdf)
    run(app)
    copy = tmp_path / "a-different-name.pdf"
    shutil.copy(pdf, copy)
    again = lib.add_file(copy)
    assert again["duplicate"] is True and "already in your knowledge base" in again["message"]
    assert again["note_id"] == lib.get(doc_id)["note_id"] and again["task"] is None
    assert len(list(app.paths.library_originals_dir.rglob("*.pdf"))) == 1
    assert list(app.paths.library_originals_dir.rglob("*.tmp")) == []
    assert app.db.scalar("SELECT COUNT(*) FROM research_tasks WHERE kind = 'import'") == 1


def test_a_book_added_the_ordinary_way_is_recognised_and_the_other_way_round(app, lib, tmp_path):
    small = make_pdf(tmp_path / "small.pdf", pages=6, front=0)
    first = app.ingest.ingest_path(small, lookup_metadata=False, use_ai=False)
    assert first.status == "created"
    again = lib.add_file(small)
    assert again["duplicate"] is True and again["note_id"] == first.note["id"]

    big = make_pdf(tmp_path / "big.pdf", pages=30)
    doc_id = add(lib, big)
    run(app)
    second = app.ingest.ingest_path(big, lookup_metadata=False, use_ai=False)
    assert second.status == "duplicate" and second.note["id"] == lib.get(doc_id)["note_id"]
    assert second.file == "SYNAPSE document library"


def test_a_library_book_cannot_be_reprocessed_as_an_ordinary_document(app, lib, tmp_path):
    from synapse_os.ingest.service import IngestError

    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=20))
    run(app)
    row = app.db.one("SELECT id FROM ingested_files WHERE stored_path = ?", (f"libdoc:{doc_id}",))
    with pytest.raises(IngestError, match="Re-read"):
        app.ingest.reprocess(row["id"])


# ------------------------------------------------------------------------------------------------ files in place
def test_reference_mode_reads_the_file_where_it_is_and_never_changes_it(app, lib, tmp_path):
    shelf = tmp_path / "shelf"
    shelf.mkdir()
    pdf = make_pdf(shelf / "bio.pdf", pages=30)
    digest = sha256(pdf)
    doc_id = add(lib, pdf, mode="reference")
    assert not list(app.paths.library_originals_dir.rglob("*.pdf"))  # no copy was made
    assert states(app) == ["completed"]
    book = lib.get(doc_id)
    assert book["state"] == "done" and "referenced, not copied" in book["stored_in"]
    lib.remove(doc_id, permanent=True)
    assert pdf.exists() and sha256(pdf) == digest  # even a permanent removal never touches your own file


@pytest.mark.parametrize("change", ["same-size", "longer"])
def test_a_referenced_file_that_changed_is_refused_once(app, lib, tmp_path, change):
    pdf = make_pdf(tmp_path / "bio.pdf", pages=20)
    doc_id = add(lib, pdf, mode="reference")
    data = bytearray(pdf.read_bytes())
    if change == "same-size":
        data[100] ^= 0x01
    else:
        data += b"\n% appended\n"
    pdf.write_bytes(bytes(data))
    assert states(app) == ["flagged"]
    book = lib.get(doc_id)
    assert book["state"] == "failed" and "changed" in book["error"]
    assert "import-failure" in review_kinds(app) and task_of(lib, doc_id)["attempts"] == 0
    assert run(app) == []  # a problem retrying cannot fix is not retried


def test_an_encrypted_book_fails_once_with_a_reason_and_is_not_retried(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "locked.pdf", pages=12, encrypt="secret")
    epub = make_epub(tmp_path / "protected.epub", ["one", "two"], drm=True)
    ids = {"pdf": add(lib, pdf), "epub": add(lib, epub)}
    assert sorted(states(app)) == ["flagged", "flagged"]
    assert "password" in lib.get(ids["pdf"])["error"].lower()
    assert "drm" in lib.get(ids["epub"])["error"].lower()
    for doc_id in ids.values():
        assert lib.get(doc_id)["state"] == "failed" and lib.get(doc_id)["passages"] == 0
        assert task_of(lib, doc_id)["attempts"] == 0
    assert review_kinds(app).count("import-failure") == 2
    assert run(app) == []


# ------------------------------------------------------------------------------------------------ removal
def test_removing_a_book_removes_everything_derived_from_it(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "bio.pdf", pages=30)
    doc_id = add(lib, pdf)
    run(app)
    note_id = lib.get(doc_id)["note_id"]
    stored = list(app.paths.library_originals_dir.rglob("*.pdf"))
    assert len(stored) == 1

    report = lib.remove(doc_id)
    assert report["notes"] and lib.store.doc(doc_id) is None
    assert lib.store.stats()["passages"] == 0 and lib.search('"zeta0003"') == []
    assert app.db.one("SELECT 1 FROM notes WHERE id = ?", (note_id,)) is None
    assert app.db.one("SELECT 1 FROM ingested_files WHERE stored_path = ?", (f"libdoc:{doc_id}",)) is None
    assert not list(app.paths.library_originals_dir.rglob("*.pdf"))
    assert [p.name for p in (app.paths.trash_dir / "originals").glob("*.pdf")] == [stored[0].name]  # recoverable
    again = lib.add_file(pdf)  # and the same book can be added again afterwards
    assert again["duplicate"] is False


def test_a_permanent_removal_deletes_the_stored_copy(app, lib, tmp_path):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=20))
    run(app)
    lib.remove(doc_id, permanent=True)
    assert not list(app.paths.library_originals_dir.rglob("*.pdf"))
    assert not (app.paths.trash_dir / "originals").exists() or not list((app.paths.trash_dir / "originals").iterdir())


def test_removing_a_book_that_is_being_imported_stops_the_import(app, lib, tmp_path, monkeypatch, batches):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    stop_after(monkeypatch, 2)
    assert states(app) == ["deferred"]
    task_id = lib.store.doc(doc_id)["task_id"]
    lib.remove(doc_id)
    assert app.nocturne.store.require(task_id)["state"] == "cancelled"
    assert lib.store.stats()["passages"] == 0 and run(app) == []


# ------------------------------------------------------------------------------------------------ personal data
def with_a_social_security_number(i, label):
    lines = default_text(i, label)
    if i == 12:
        lines.append("Patient SSN 123-45-6789 was recorded.")
    return lines


def test_personal_identifiers_pause_the_import_until_you_approve(app, lib, tmp_path):
    doc_id = add(lib, make_pdf(tmp_path / "cases.pdf", pages=40, text=with_a_social_security_number))
    assert states(app) == ["paused"]
    stopped = lib.get(doc_id)
    assert stopped["state"] == "awaiting-approval" and stopped["pages_read"] == 10
    assert stopped["sensitive"]["approved"] is False and "us-ssn" in stopped["sensitive"]["kinds"]
    assert "approval-required" in review_kinds(app)
    # nothing from the flagged pages was stored, and the number is not in the index at all
    assert lib.search('"zeta0003"') and lib.search('"zeta0012"') == []
    assert lib.store.search('"6789"') == [] and not lib.page(doc_id, 13)["text"]
    assert run(app) == []  # it waits for you

    lib.action(doc_id, "approve")  # approved in the same second as the question: that must still count
    assert states(app) == ["completed"]
    book = lib.get(doc_id)
    assert book["state"] == "done" and book["privacy"] == "restricted" and book["passages"] == 40
    page = lib.page(doc_id, 13)["text"]
    assert "123-45-6789" not in page and "[redacted us-ssn]" in page
    assert lib.store.search('"6789"') == []
    assert lib.search('"zeta0012"', privacy_max="private") == []  # restricted books are not offered to a provider
    assert lib.search('"zeta0012"', privacy_max="restricted")
    row, text, _ = app.notes.read(book["note_id"])
    assert row["privacy"] == "restricted" and "redacted" in text


def test_cancelling_instead_of_approving_keeps_the_identifiers_out(app, lib, tmp_path):
    doc_id = add(lib, make_pdf(tmp_path / "cases.pdf", pages=40, text=with_a_social_security_number))
    assert states(app) == ["paused"]
    assert lib.action(doc_id, "cancel")["state"] == "cancelled"
    assert lib.store.search('"6789"') == [] and lib.page(doc_id, 13)["text"] in ("", None)
    assert "approval-required" not in review_kinds(app)  # the question is closed along with the task


# ------------------------------------------------------------------------------------------------ limits
def test_size_and_storage_limits_refuse_a_book_before_anything_is_stored(app, lib, tmp_path, monkeypatch):
    first = make_pdf(tmp_path / "a.pdf", pages=30)
    size = first.stat().st_size
    app.config.library.max_document_gb = size / 2 / GB
    with pytest.raises(LibraryError, match="per document"):
        lib.add_file(first)
    app.config.library.max_document_gb = 4.0
    app.config.library.max_storage_gb = size * 1.5 / GB
    lib.add_file(first)
    with pytest.raises(LibraryError, match="its limit of"):
        lib.add_file(make_pdf(tmp_path / "b.pdf", pages=31))
    app.config.library.max_storage_gb = 250.0
    real = lib.space()
    monkeypatch.setattr(lib, "space", lambda: {**real, "free_bytes": 2 * GB, "min_free_bytes": 5 * GB})
    with pytest.raises(LibraryError, match="free"):
        lib.add_file(make_pdf(tmp_path / "c.pdf", pages=32))
    assert app.db.scalar("SELECT COUNT(*) FROM research_tasks WHERE kind = 'import'") == 1  # nothing half-added
    assert not list(app.paths.library_originals_dir.glob(".*.tmp"))


def test_only_pdf_and_epub_files_that_look_right_are_accepted(app, lib, tmp_path):
    text = tmp_path / "notes.txt"
    text.write_text("not a book")
    with pytest.raises(LibraryError, match="only PDF and EPUB"):
        lib.add_file(text)
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"this is not a pdf" * 100)
    with pytest.raises(LibraryError, match="does not look like a real PDF"):
        lib.add_file(fake)
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(LibraryError, match="empty"):
        lib.add_file(empty)
    with pytest.raises(LibraryError, match="Unknown privacy"):
        lib.add_file(make_pdf(tmp_path / "ok.pdf", pages=5), privacy="secret-ish")


def test_a_nearly_full_disk_pauses_the_import_and_it_continues_when_there_is_room(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    with monkeypatch.context() as patch:
        patch.setattr(importer.shutil, "disk_usage", lambda path: SimpleNamespace(free=1 * GB, total=100 * GB,
                                                                                 used=99 * GB))
        assert states(app) == ["deferred"]
    task = task_of(lib, doc_id)
    assert "free" in task["message"] and lib.store.doc(doc_id)["next_page"] == 0
    make_due(app, task["id"])
    assert states(app) == ["completed"] and lib.get(doc_id)["state"] == "done"


# ------------------------------------------------------------------------------------------------ the queue
def test_imports_run_while_research_is_off_and_outside_the_research_window(app, lib, tmp_path):
    app.config.nocturne.enabled = False
    app.config.nocturne.schedule = "custom"
    app.config.nocturne.days = []  # research is allowed on no day at all
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=20))
    assert states(app) == ["completed"] and lib.get(doc_id)["state"] == "done"


def test_imports_can_be_told_to_follow_the_research_schedule(app, lib, tmp_path):
    app.config.nocturne.schedule = "custom"
    app.config.nocturne.days = []
    app.config.nocturne.imports_follow_schedule = True
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=20))
    assert run(app) == []
    assert "research days" in task_of(lib, doc_id)["message"]
    app.config.nocturne.schedule = "always"  # (a time-of-day window would make this test depend on the clock)
    assert states(app) == ["completed"]


def test_a_game_in_the_foreground_holds_the_import_back(app, lib, tmp_path):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=20))
    app.nocturne.sensors.read = lambda fresh=False: GAME
    assert run(app) == []
    assert "full-screen game" in task_of(lib, doc_id)["message"] and lib.get(doc_id)["state"] == "queued"
    app.nocturne.sensors.read = lambda fresh=False: IDLE
    assert states(app) == ["completed"]


def test_an_import_stops_between_batches_when_a_game_starts(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    original = Import.screen
    calls = {"n": 0}

    def game_starts_after_two_batches(self, batch, start):
        calls["n"] += 1
        if calls["n"] == 3:
            app.nocturne.sensors.read = lambda fresh=False: GAME
        return original(self, batch, start)

    monkeypatch.setattr(Import, "screen", game_starts_after_two_batches)
    assert states(app) == ["deferred"]
    assert lib.store.doc(doc_id)["next_page"] == 30  # it finished the batch it was reading, then gave way


# ------------------------------------------------------------------------------------------------ asking questions
def test_questions_can_use_a_book_that_is_half_imported_and_the_import_gives_way(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=60))
    original = Import.screen

    def slowly(self, batch, start):
        time.sleep(0.15)  # long enough for the test to watch from outside
        return original(self, batch, start)

    monkeypatch.setattr(Import, "screen", slowly)
    worker = threading.Thread(target=lambda: run(app), daemon=True)
    worker.start()

    def read():
        doc = lib.store.doc(doc_id)
        return doc["next_page"] if doc else 0

    deadline = time.monotonic() + 20
    while read() < 10 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert 10 <= read() < 60
    # searching while the import is writing pages works, and finds what has been read so far
    assert lib.search('"zeta0003"') and lib.get(doc_id)["state"] == "reading"

    with app.nocturne.interactive():  # you are asking SYNAPSE something: the import waits
        time.sleep(0.9)  # the batch being read finishes, then the import notices the question
        waiting_at = read()
        time.sleep(0.9)
        assert read() == waiting_at < 60
        assert lib.search('"zeta0003"')  # and the book is still usable for the answer
    worker.join(60)
    assert not worker.is_alive() and lib.get(doc_id)["state"] == "done" and lib.store.stats()["passages"] == 60


# ------------------------------------------------------------------------------------------------ other formats
def test_an_epub_is_imported_by_chapter(app, lib, tmp_path):
    chapters = [f"This chapter is about immunology and carries the token omega{i:03d}." for i in range(6)]
    doc_id = add(lib, make_epub(tmp_path / "immunology.epub", chapters))
    assert states(app) == ["completed"]
    book = lib.get(doc_id)
    assert book["state"] == "done" and book["kind"] == "epub" and book["pages"] == 6 and book["passages"] == 6
    assert book["title"] == "Open Immunology"
    hit = lib.search('"omega003"')[0]
    assert hit["page_name"] == "chapter 4" and hit["doc_id"] == doc_id
    row, text, _ = app.notes.read(book["note_id"])
    assert "6 chapters" in text and "divided into chapters" in text
    with pytest.raises(LibraryError, match="chapters 1 to 6"):
        lib.page(doc_id, 9)


def test_pages_without_text_are_counted_and_flagged_for_review(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "scan.pdf", pages=40, blank=tuple(range(4, 20)))  # 16 pages with no text layer
    doc_id = add(lib, pdf)
    run(app)
    book = lib.get(doc_id)
    assert book["state"] == "done" and book["pages_empty"] == 16 and book["passages"] == 24
    assert "import-quality" in review_kinds(app)
    item = app.db.one("SELECT detail FROM review_items WHERE kind = 'import-quality'")
    assert "OCR" in item["detail"]


# ------------------------------------------------------------------------------------------------ the note is yours
def test_your_edits_to_the_books_note_are_kept(app, lib, tmp_path, monkeypatch):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=40))
    resume = stop_after(monkeypatch, 2)
    assert states(app) == ["deferred"]
    note_id = lib.get(doc_id)["note_id"]

    def rewrite(doc):  # you edit the generated "How to cite" section in Obsidian
        doc.replace_titled_section("How to cite", ["My own citation, in my own style."])
        return True

    app.notes.patch(note_id, rewrite, history="edited by hand")
    resume()
    make_due(app, task_of(lib, doc_id)["id"])
    assert states(app) == ["completed"]
    _, text, _ = app.notes.read(note_id)
    assert "My own citation, in my own style." in text  # kept
    # the parts you did not touch were brought up to date
    assert "being read in the background" not in text and "**Read:**" in text


def test_reading_a_book_again_rebuilds_its_pages_without_a_second_note(app, lib, tmp_path):
    doc_id = add(lib, make_pdf(tmp_path / "bio.pdf", pages=30))
    other = add(lib, make_pdf(tmp_path / "other.pdf", pages=31))
    run(app)
    note_id = lib.get(doc_id)["note_id"]
    lib.reread(doc_id)
    assert lib.get(doc_id)["state"] == "queued" and lib.store.doc(doc_id)["passages"] == 0
    assert lib.search('"zeta0003"') == [] or all(h["doc_id"] != doc_id for h in lib.search('"zeta0003"'))
    assert states(app) == ["completed"]
    again = lib.get(doc_id)
    assert again["state"] == "done" and again["passages"] == 30 and again["note_id"] == note_id
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == 2  # one per book
    lib.reread(other)
    with pytest.raises(LibraryError, match="being imported"):
        lib.reread(other)  # not while it is in the queue


def test_explicit_page_index_preserves_an_existing_ordinary_import(app, lib, tmp_path):
    pdf = make_pdf(tmp_path / "previously-imported.pdf", pages=40)
    ordinary = app.ingest.ingest_path(pdf, use_ai=False, lookup_metadata=False, privacy="restricted")
    _, before, _ = app.notes.read(ordinary.note["id"])

    doc_id = add(lib, pdf, mode="reference", index_existing=True, privacy="public")
    assert states(app) == ["completed"]
    doc = lib.get(doc_id)
    assert doc["privacy"] == "restricted" and doc["pages_read"] == 40
    assert doc["note_id"] != ordinary.note["id"]
    assert app.notes.read(ordinary.note["id"])[1] == before
    assert lib.add_file(pdf, mode="reference", index_existing=True)["duplicate"]
