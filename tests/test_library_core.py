"""The document library's building blocks: the page index, book details, and the page reader with its limits."""

import time

import pytest

from synapse_os.library import meta, reader as lreader
from synapse_os.library.reader import EpubReader, PdfPageReader, ReaderError
from synapse_os.library.store import LibraryStore, rowid, split_passages, split_rowid
from tests.books import FRONT, make_epub, make_pdf


@pytest.fixture()
def store(tmp_path):
    s = LibraryStore(tmp_path / "library.db")
    yield s
    s.close()


def new_doc(store, **kw):
    return store.create_doc(kind="pdf", original_name="b.pdf", stored="library:x", size=1, privacy="private",
                            source="test", **kw)


def page(n, text, status="ok", error=None):
    return {"page": n, "text": text, "status": status, "error": error}


# ================================================================================================= the page index
def test_rowids_say_where_a_passage_is():
    assert split_rowid(rowid(7, 1234, 5)) == (7, 1234, 5)
    assert rowid(2, 0) > rowid(1, 999_999, 999)


def test_pages_are_stored_once_even_when_written_again(store):
    doc = new_doc(store)
    pages = [page(0, "The mitochondrion makes ATP."), page(1, "")] + [page(2, "Ribosomes build proteins.")]
    first = store.write_pages(doc["seq"], pages, next_page=3)
    assert first["passages"] == 2 and first["empty"] == 1
    again = store.write_pages(doc["seq"], pages, next_page=3)
    assert again["passages"] == 0 and again["chars"] == 0  # rewriting the same pages changes nothing
    row = store.doc(doc["id"])
    assert row["passages"] == 2 and row["next_page"] == 3 and row["pages_empty"] == 1
    # a corrected page replaces the old text instead of adding to it
    store.write_pages(doc["seq"], [page(0, "The mitochondrion makes ATP by oxidative phosphorylation.")], next_page=3)
    assert store.doc(doc["id"])["passages"] == 2
    assert "oxidative" in store.page_text(doc["seq"], 0)


def test_unreadable_and_scanned_pages_are_recorded_not_hidden(store):
    doc = new_doc(store)
    store.write_pages(doc["seq"], [page(0, "text"), page(1, "", "failed", "timeout: it took too long"),
                                   page(2, "recognised words here", "ocr")], next_page=3)
    row = store.doc(doc["id"])
    assert (row["pages_failed"], row["pages_ocr"]) == (1, 1)
    issues = {i["page"]: i for i in store.issues(doc["seq"])}
    assert issues[1]["status"] == "failed" and "timeout" in issues[1]["detail"]
    assert issues[2]["status"] == "ocr"
    # the page that was fixed later stops being an issue
    store.write_pages(doc["seq"], [page(1, "now it reads")], next_page=3)
    assert store.doc(doc["id"])["pages_failed"] == 0


def test_a_very_long_page_is_split_and_read_back_whole(store):
    para = "Antibodies bind antigens. " * 40
    text = "\n\n".join(para for _ in range(12))
    parts = split_passages(text, 3500)
    assert len(parts) > 1 and all(len(p) <= 3500 for p in parts)
    doc = new_doc(store)
    store.write_pages(doc["seq"], [page(0, text)], next_page=1)
    assert store.doc(doc["id"])["passages"] == len(parts)
    assert store.page_text(doc["seq"], 0).count("Antibodies bind antigens.") == text.count("Antibodies bind antigens.")


def test_search_finds_the_page_and_respects_the_allowed_documents(store):
    a, b = new_doc(store), store.create_doc(kind="pdf", original_name="c.pdf", stored="library:y", size=1,
                                            privacy="private", source="test")
    store.write_pages(a["seq"], [page(0, "Dengue virus is transmitted by Aedes mosquitoes."),
                                 page(1, "Wolbachia reduces dengue transmission.")], next_page=2)
    store.write_pages(b["seq"], [page(0, "Dengue fever causes high fever.")], next_page=1)
    hits = store.search('"dengue"', limit=10)
    assert {(h["seq"], h["page"]) for h in hits} == {(a["seq"], 0), (a["seq"], 1), (b["seq"], 0)}
    only_a = store.search('"dengue"', limit=10, allowed={a["seq"]})
    assert {h["seq"] for h in only_a} == {a["seq"]}
    assert "\x02" in only_a[0]["snippet"]  # matched words are marked
    assert store.search('"unmatched" AND (', limit=5) == []  # a malformed expression finds nothing, never fails


def test_removing_a_document_removes_every_page_section_and_issue(store):
    doc = new_doc(store)
    store.set_sections(doc["seq"], [{"ord": 0, "title": "Chapter 1", "level": 0, "start": 0, "end": 2}])
    store.write_pages(doc["seq"], [page(0, "one"), page(1, "", "failed", "x")], next_page=2)
    other = store.create_doc(kind="pdf", original_name="o.pdf", stored="library:o", size=1, privacy="private",
                             source="test")
    store.write_pages(other["seq"], [page(0, "keep me")], next_page=1)
    assert store.delete_doc(doc) == 1
    assert store.doc(doc["id"]) is None and store.sections(doc["seq"]) == [] and store.issues(doc["seq"]) == []
    assert store.page_text(other["seq"], 0) == "keep me"
    assert store.stats()["passages"] == 1


def test_the_most_specific_section_of_a_page(store):
    doc = new_doc(store)
    store.set_sections(doc["seq"], [
        {"ord": 0, "title": "Chapter 1", "level": 0, "start": 0, "end": 20},
        {"ord": 1, "title": "1.1 Cells", "level": 1, "start": 0, "end": 10},
        {"ord": 2, "title": "1.2 Tissues", "level": 1, "start": 10, "end": 20}])
    assert store.section_of(doc["seq"], 4)["title"] == "1.1 Cells"
    assert store.section_of(doc["seq"], 10)["title"] == "1.2 Tissues"
    assert store.section_of(doc["seq"], 25) is None


# ================================================================================================= book details
def test_details_come_only_from_what_the_file_states():
    info = {"metadata": {"title": "Biology 2e", "author": "OpenStax"}, "first_pages": ["Biology 2e", FRONT]}
    got = meta.detect(info, "Biology2e-WEB.pdf")
    f, origin = got["fields"], got["from"]
    assert f["title"] == "Biology 2e" and f["authors"] == ["OpenStax"] and f["year"] == 2024
    assert f["isbn"] == "9781947172524" and f["other_isbns"][0]["isbn"] == "9781947172517"
    assert f["license"] == "CC BY 4.0" and f["edition"] == "second edition" and f["copyright_holder"] == "OpenStax"
    assert origin["year"] == "the copyright line" and origin["title"] == "the file's own metadata"
    assert meta.citation(f) == "OpenStax (2024). Biology 2e, second edition. ISBN 9781947172524."


def test_missing_details_are_named_never_invented():
    got = meta.detect({"metadata": {}, "first_pages": ["Mystery Book\n\nSome words about cells."]}, "mystery_book.pdf")
    f = got["fields"]
    assert f["title"] == "mystery book" and "file name" in got["from"]["title"]
    assert not {"authors", "year", "isbn", "doi", "license"} & set(f)
    cite = meta.citation(f)
    assert "not stated in the file" in cite and "authors" in cite and "year" in cite


def test_isbns_need_a_valid_check_digit():
    assert meta.isbn13_ok("9781947172524") and not meta.isbn13_ok("9781947172525")
    assert meta.isbn10_ok("0306406152") and not meta.isbn10_ok("0306406153")
    got = meta.detect({"metadata": {}, "first_pages": ["ISBN-13: 978-1-947172-99-8"]}, "x.pdf")
    assert "isbn" not in got["fields"]


def test_a_generic_pdf_title_is_not_a_title():
    got = meta.detect({"metadata": {"title": "Microsoft Word - draft7.docx"}, "first_pages": []}, "Cell_Biology.pdf")
    assert got["fields"]["title"] == "Cell Biology"


def test_sections_follow_the_bookmarks_or_fall_back_to_even_stretches():
    outline = [{"title": "Part", "level": 0, "page": 0}, {"title": "A", "level": 1, "page": 0},
               {"title": "B", "level": 1, "page": 5}, {"title": "Two", "level": 0, "page": 8}]
    secs = meta.sections_from_outline(outline, 12)
    assert [(s["title"], s["start"], s["end"]) for s in secs] == [("Part", 0, 8), ("A", 0, 5), ("B", 5, 8),
                                                                  ("Two", 8, 12)]
    assert meta.sections_from_outline([{"title": "far", "level": 0, "page": 99}], 12) == []
    by_size = meta.sections_by_size(60, 25)
    assert [(s["start"], s["end"]) for s in by_size] == [(0, 25), (25, 50), (50, 60)]


def test_page_names_use_the_printed_number_when_it_differs():
    assert meta.page_name("237", 250) == "p. 237 (PDF page 251)"
    assert meta.page_name("5", 4) == "p. 5"
    assert meta.page_name(None, 4) == "p. 5"


# ================================================================================================= the page reader
@pytest.fixture(params=["child", "in-process"])
def mode(request):
    return request.param == "in-process"


def test_pdf_pages_labels_and_bookmarks_are_read_in_either_mode(tmp_path, mode):
    book = make_pdf(tmp_path / "b.pdf", pages=30, front=4)
    r = PdfPageReader(book, in_process=mode)
    try:
        info = r.open()
        assert info["pages"] == 30 and info["labels"][:6] == ["i", "ii", "iii", "iv", "1", "2"]
        assert info["metadata"]["title"] == "A Test Book of Biology"
        assert {o["title"] for o in info["outline"]} >= {"Chapter 1: Topic 1", "1.1 First section"}
        pages = r.read(3, 8)
        assert [p["page"] for p in pages] == [3, 4, 5, 6, 7]
        assert "zeta0005" in pages[2]["text"] and all(p["status"] == "ok" for p in pages)
        assert r.read(28, 99)[-1]["page"] == 29  # the end is clamped to the document
    finally:
        r.close()


def test_the_reader_does_not_load_the_whole_document(tmp_path):
    book = make_pdf(tmp_path / "b.pdf", pages=200, front=4)
    r = PdfPageReader(book)
    try:
        r.open()
        r.read(0, 200)
        assert 0 < r.peak_mb < 400  # a 200-page document needs a fraction of the limit, the file is read on demand
    finally:
        r.close()


def test_a_planted_module_next_to_the_document_is_never_run(tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    marker = tmp_path / "pwned"
    for name in ("pypdf.py", "json.py", "psutil.py"):
        (folder / name).write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    book = make_pdf(folder / "b.pdf", pages=6, front=1)
    r = PdfPageReader(book)
    try:
        r.open()
        assert r.read(0, 6)[0]["status"] == "ok"
    finally:
        r.close()
    assert not marker.exists()


def test_one_page_that_crashes_the_reader_is_lost_and_the_rest_are_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_TEST_WORKER_FAULTS", "crash:7")
    book = make_pdf(tmp_path / "b.pdf", pages=12, front=2)
    r = PdfPageReader(book)
    try:
        r.open()
        pages = r.read(4, 12)
    finally:
        r.close()
    status = {p["page"]: p["status"] for p in pages}
    assert status[7] == "failed" and [s for n, s in status.items() if n != 7] == ["ok"] * 7
    assert "crash" in pages[3]["error"] and r.kills["crash"] >= 1 and r.restarts >= 1


def test_a_page_that_hangs_is_given_up_on_after_its_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_TEST_WORKER_FAULTS", "hang:2")
    monkeypatch.setattr(lreader, "PAGE_TIMEOUT_S", 1.5)
    book = make_pdf(tmp_path / "b.pdf", pages=5, front=1)
    r = PdfPageReader(book, step_timeout=2.0)
    try:
        r.open()
        began = time.monotonic()
        pages = r.read(0, 5)
        took = time.monotonic() - began
    finally:
        r.close()
    assert [p["status"] for p in pages] == ["ok", "ok", "failed", "ok", "ok"]
    assert "timeout" in pages[2]["error"] and took < 30 and r.kills["timeout"] >= 1


def test_a_page_that_uses_too_much_memory_is_killed(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_TEST_WORKER_FAULTS", "bloat:1")
    book = make_pdf(tmp_path / "b.pdf", pages=3, front=1)
    r = PdfPageReader(book, memory_mb=300, step_timeout=60)
    try:
        r.open()
        pages = r.read(0, 3)
    finally:
        r.close()
    assert [p["status"] for p in pages] == ["ok", "failed", "ok"]
    assert "memory" in pages[1]["error"] and r.kills["memory"] >= 1


def test_a_long_read_restarts_the_reader_now_and_then(tmp_path):
    book = make_pdf(tmp_path / "b.pdf", pages=30, front=2)
    r = PdfPageReader(book, restart_pages=10)
    try:
        r.open(details=False)
        out = []
        for start in range(0, 30, 5):
            out += r.read(start, start + 5)
    finally:
        r.close()
    assert [p["page"] for p in out] == list(range(30)) and all(p["status"] == "ok" for p in out)


def test_encrypted_and_non_pdf_files_are_refused_with_a_reason(tmp_path, mode):
    locked = make_pdf(tmp_path / "locked.pdf", pages=3, front=1, encrypt="secret")
    r = PdfPageReader(locked, in_process=mode)
    with pytest.raises(ReaderError) as err:
        r.open()
    assert err.value.code == "encrypted"
    r.close()
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"this is not a pdf at all")
    r = PdfPageReader(fake, in_process=mode)
    with pytest.raises(ReaderError) as err:
        r.open()
    assert err.value.code in ("unreadable", "protocol")
    r.close()


def test_epub_chapters_are_units_and_drm_is_refused(tmp_path):
    book = make_epub(tmp_path / "b.epub", ["Antibodies bind antigens.", "T cells recognise peptides."])
    r = EpubReader(book)
    info = r.open()
    assert info["pages"] == 2 and info["metadata"]["title"] == "Open Immunology" and info["labels"] is None
    chapters = r.read(0, 2)
    assert "Antibodies" in chapters[0]["text"] and chapters[1]["page"] == 1
    r.close()
    with pytest.raises(ReaderError) as err:
        EpubReader(make_epub(tmp_path / "drm.epub", ["x"], drm=True)).open()
    assert err.value.code == "drm"


def test_a_bad_page_among_the_first_pages_does_not_stop_a_book_opening(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_TEST_WORKER_FAULTS", "crash:1")
    book = make_pdf(tmp_path / "b.pdf", pages=20, front=2)
    r = PdfPageReader(book)
    try:
        info = r.open()
    finally:
        r.close()
    assert info["pages"] == 20 and info["first_pages"][1] == "" and "zeta0000" in info["first_pages"][0]
