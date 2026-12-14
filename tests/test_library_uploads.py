"""Resumable chunked uploads of large books (``library/uploads.py``), at the level of the upload manager.

A book is sent in pieces; each piece is confirmed only once it is on disk; a dropped connection, a restart or a
damaged piece never corrupts the file. These tests send small books in tiny pieces (the piece size is patched), and
one test sends tens of megabytes to check that memory does not grow with the size of the file."""

import hashlib
import os
import time
import tracemalloc

import pytest

from synapse_os.library.service import GB
from synapse_os.library.uploads import UploadError, UploadManager
from synapse_os.nocturne.gates import Reading
from synapse_os.util import iso
from tests.books import make_pdf

IDLE = Reading(cpu_percent=5.0, memory_percent=20.0, on_battery=False, battery_percent=None, idle_seconds=None,
               fullscreen=None, gpu=[])
PIECE = 4096


@pytest.fixture()
def lib(app, monkeypatch):
    cfg = app.config.library
    cfg.in_process = True
    cfg.pages_per_step = 10
    cfg.min_free_gb = 0.05
    app.nocturne.sensors.read = lambda fresh=False: IDLE
    monkeypatch.setattr(UploadManager, "chunk_size", property(lambda self: PIECE))
    return app.library


@pytest.fixture()
def book(tmp_path):
    path = make_pdf(tmp_path / "Biology 2e.pdf", pages=40)
    data = path.read_bytes()
    assert len(data) > 3 * PIECE, "the test book must need several pieces"
    return data


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pieces(data: bytes, size: int = PIECE):
    for start in range(0, len(data), size):
        yield start, data[start:start + size]


def send(lib, data: bytes, *, device="dev-a", name="Biology 2e.pdf", finish=True, **options):
    """Create an upload and send every piece. Returns (upload view, manager)."""
    up = lib.uploads
    view = up.create(device=device, filename=name, size=len(data), **options)
    for offset, piece in pieces(data):
        up.write_chunk(view["id"], device, offset, piece)
    if finish:
        view = up.complete(view["id"], device, wait=True)
    return view, up


def run(app):
    return app.nocturne.run_pending(queues=("ingest",))


def spool_files(lib):
    spool = lib.app.paths.library_spool_dir
    return sorted(p.name for p in spool.iterdir()) if spool.exists() else []


# ================================================================================================ the happy path
def test_a_book_sent_in_pieces_is_registered_and_imported(app, lib, book):
    view, up = send(lib, book)
    assert view["status"] == "done", view
    doc = lib.store.doc(view["doc_id"])
    assert doc["source"] == "upload"
    assert doc["sha256"] == sha(book)
    assert doc["stored"].startswith("library:originals/")
    assert lib.path_of(doc).read_bytes() == book  # the file in the library is exactly what was sent
    assert spool_files(lib) == [], "the spool file is moved into the library, not left behind"
    assert doc["task_id"], "the import is queued in NOCTURNE"

    states = [r["state"] for r in run(app)]
    assert states and all(s in ("completed", "flagged") for s in states), states
    done = lib.get(doc["id"])
    assert done["state"] == "done" and done["pages"] == 40
    assert "token zeta0010" in lib.page(doc["id"], 11)["text"]  # a page was really read from the uploaded file


def test_progress_is_reported_while_pieces_arrive(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    assert view["received"] == 0 and view["progress"] == 0.0 and view["chunk_size"] == PIECE
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    mid = up.get(view["id"], "dev-a")
    assert mid["received"] == PIECE and 0 < mid["progress"] < 1
    assert mid["status"] == "open"


# ================================================================================================ offsets and resume
def test_a_wrong_offset_is_answered_with_the_real_one(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    for wrong in (0, PIECE - 1, 2 * PIECE):
        with pytest.raises(UploadError) as err:
            up.write_chunk(view["id"], "dev-a", wrong, book[wrong:wrong + PIECE])
        assert err.value.status == 409 and err.value.received == PIECE
    # nothing was written by the refused pieces
    assert lib.app.paths.library_spool_dir.joinpath(f"{view['id']}.part").stat().st_size == PIECE


def test_a_piece_that_fails_halfway_leaves_no_trace(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    with pytest.raises(RuntimeError):
        with up.chunk(view["id"], "dev-a", PIECE) as piece:
            piece.write(book[PIECE:PIECE + 1000])
            raise RuntimeError("the connection dropped")
    again = up.get(view["id"], "dev-a")
    assert again["received"] == PIECE
    # sending the same piece again works, and the finished file is exact
    for offset, piece in pieces(book):
        if offset >= PIECE:
            up.write_chunk(view["id"], "dev-a", offset, piece)
    done = up.complete(view["id"], "dev-a", wait=True)
    assert done["status"] == "done"
    assert lib.path_of(lib.store.doc(done["doc_id"])).read_bytes() == book


def test_bytes_left_by_a_failed_piece_never_end_up_in_the_book(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    spool = lib.app.paths.library_spool_dir / f"{view['id']}.part"
    with open(spool, "ab") as fh:  # what a killed process could leave behind: bytes that were never confirmed
        fh.write(b"JUNK" * 500)
    for offset, piece in pieces(book):
        if offset >= PIECE:
            up.write_chunk(view["id"], "dev-a", offset, piece)
    done = up.complete(view["id"], "dev-a", wait=True)
    assert done["status"] == "done"
    assert lib.path_of(lib.store.doc(done["doc_id"])).read_bytes() == book


def test_the_same_file_resumes_after_a_restart(app, lib, book):
    up = lib.uploads
    first = up.create(device="dev-a", filename="b.pdf", size=len(book), fingerprint="b.pdf|size|mtime")
    up.write_chunk(first["id"], "dev-a", 0, book[:PIECE])
    up.write_chunk(first["id"], "dev-a", PIECE, book[PIECE:2 * PIECE])

    restarted = UploadManager(lib)  # a new process knows only the database and the spool file
    again = restarted.create(device="dev-a", filename="b.pdf", size=len(book), fingerprint="b.pdf|size|mtime")
    assert again["resumed"] is True and again["id"] == first["id"] and again["received"] == 2 * PIECE
    for offset, piece in pieces(book):
        if offset >= again["received"]:
            restarted.write_chunk(again["id"], "dev-a", offset, piece)
    done = restarted.complete(again["id"], "dev-a", wait=True)
    assert done["status"] == "done" and sha(book) == lib.store.doc(done["doc_id"])["sha256"]
    # another device with the same fingerprint starts its own upload, it never joins someone else's
    other = restarted.create(device="dev-b", filename="b.pdf", size=len(book), fingerprint="b.pdf|size|mtime")
    assert other["resumed"] is False and other["id"] != first["id"]


def test_a_spool_file_shorter_than_the_count_is_trusted_over_the_count(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book), fingerprint="fp")
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    up.write_chunk(view["id"], "dev-a", PIECE, book[PIECE:2 * PIECE])
    spool = lib.app.paths.library_spool_dir / f"{view['id']}.part"
    with open(spool, "r+b") as fh:  # the second piece never reached the disk (a power cut)
        fh.truncate(PIECE)
    with pytest.raises(UploadError) as err:  # writing at the counted offset would leave a hole of zeros
        up.write_chunk(view["id"], "dev-a", 2 * PIECE, book[2 * PIECE:3 * PIECE])
    assert err.value.status == 409 and err.value.received == PIECE
    assert up.get(view["id"], "dev-a")["received"] == PIECE
    for offset, piece in pieces(book):
        if offset >= PIECE:
            up.write_chunk(view["id"], "dev-a", offset, piece)
    done = up.complete(view["id"], "dev-a", wait=True)
    assert lib.path_of(lib.store.doc(done["doc_id"])).read_bytes() == book


def test_pieces_cannot_be_written_twice_at_once(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    with up.chunk(view["id"], "dev-a", 0) as piece:
        piece.write(book[:PIECE])
        with pytest.raises(UploadError) as err:
            up.chunk(view["id"], "dev-a", 0).open()
        assert err.value.status == 409
    assert up.get(view["id"], "dev-a")["received"] == PIECE


# ================================================================================================ integrity
def test_a_damaged_piece_is_refused_by_its_checksum(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    piece = book[:PIECE]
    with pytest.raises(UploadError) as err:
        up.write_chunk(view["id"], "dev-a", 0, piece, checksum=sha(b"something else"))
    assert err.value.status == 422 and err.value.received == 0
    assert up.get(view["id"], "dev-a")["received"] == 0
    assert up.write_chunk(view["id"], "dev-a", 0, piece, checksum=sha(piece))["received"] == PIECE


def test_a_file_that_does_not_match_its_announced_checksum_is_rejected_and_removed(lib, book):
    view, up = send(lib, book, sha256=sha(b"not this book"))
    assert view["status"] == "failed" and "damaged" in view["error"]
    assert spool_files(lib) == [], "data that can never be accepted is not kept"
    assert lib.store.docs() == []


def test_the_announced_checksum_is_used_when_it_matches(lib, book):
    view, _up = send(lib, book, sha256=sha(book))
    assert view["status"] == "done"


def test_something_that_is_not_a_book_fails_at_the_end_and_is_removed(lib):
    data = b"This is just text, renamed to look like a PDF. " * 400
    view, _up = send(lib, data, name="notes.pdf")
    assert view["status"] == "failed" and "real PDF" in view["error"]
    assert spool_files(lib) == [] and lib.store.docs() == []


def test_more_data_than_announced_is_refused(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=PIECE + 100)
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    with pytest.raises(UploadError) as err:
        up.write_chunk(view["id"], "dev-a", PIECE, book[PIECE:PIECE + 500])
    assert err.value.status == 413
    assert up.get(view["id"], "dev-a")["received"] == PIECE


def test_a_piece_larger_than_the_piece_size_is_refused(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    with pytest.raises(UploadError) as err:
        up.write_chunk(view["id"], "dev-a", 0, book[:PIECE + 1])
    assert err.value.status == 413
    assert up.get(view["id"], "dev-a")["received"] == 0


def test_an_incomplete_upload_cannot_be_completed(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    with pytest.raises(UploadError) as err:
        up.complete(view["id"], "dev-a", wait=True)
    assert err.value.status == 409 and err.value.received == PIECE


# ================================================================================================ what is accepted
@pytest.mark.parametrize("name", ["data.zip", "paper.docx", "notes.txt", "noextension", "book.pdf.exe"])
def test_only_pdf_and_epub_books_are_accepted(lib, name):
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-a", filename=name, size=1000)
    assert err.value.status == 415


def test_an_empty_file_and_unknown_privacy_are_refused(lib):
    with pytest.raises(UploadError):
        lib.uploads.create(device="dev-a", filename="b.pdf", size=0)
    with pytest.raises(UploadError):
        lib.uploads.create(device="dev-a", filename="b.pdf", size=100, privacy="top-secret")
    with pytest.raises(UploadError):
        lib.uploads.create(device="dev-a", filename="b.pdf", size=100, sha256="not-a-hash")


def test_the_file_name_is_only_a_label(lib, book):
    view, _up = send(lib, book, name="../../etc/passwd/..\\evil.pdf")
    assert view["status"] == "done"
    assert lib.store.doc(view["doc_id"])["original_name"] == "evil.pdf"
    assert all(".." not in n for n in spool_files(lib))


# ================================================================================================ limits
def test_limits_are_checked_when_the_upload_is_created(app, lib):
    app.config.library.max_document_gb = 0.1
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-a", filename="huge.pdf", size=int(0.2 * GB))
    assert err.value.status == 413
    app.config.library.max_document_gb = 4.0

    app.config.library.max_storage_gb = 1.0
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-a", filename="huge.pdf", size=int(1.5 * GB))
    assert err.value.status == 507 and "limit" in str(err.value)
    app.config.library.max_storage_gb = 250.0

    app.config.library.min_free_gb = 100000.0  # more free space than any disk has
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-a", filename="b.pdf", size=1000)
    assert err.value.status == 507 and "free" in str(err.value)


def test_space_promised_to_unfinished_uploads_counts_against_new_ones(app, lib):
    import shutil

    free = shutil.disk_usage(app.paths.library_dir).free
    app.config.library.min_free_gb = max(0.1, (free - 3 * GB) / GB)  # room for about 3 GB, nothing more
    app.config.library.max_active_uploads = 8
    lib.uploads.create(device="dev-a", filename="a.pdf", size=2 * GB)  # nothing is sent yet, but 2 GB is promised
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-b", filename="b.pdf", size=2 * GB)
    assert err.value.status == 507
    assert lib.uploads.reserved() == 2 * GB


def test_unfinished_uploads_per_device_are_limited(app, lib):
    app.config.library.max_active_uploads = 2
    for n in range(2):
        lib.uploads.create(device="dev-a", filename=f"b{n}.pdf", size=1000)
    with pytest.raises(UploadError) as err:
        lib.uploads.create(device="dev-a", filename="b2.pdf", size=1000)
    assert err.value.status == 429
    assert lib.uploads.create(device="dev-b", filename="b.pdf", size=1000)["status"] == "open"


# ================================================================================================ who may do what
def test_an_upload_belongs_to_its_device(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    for action in (lambda: up.get(view["id"], "dev-b"),
                   lambda: up.write_chunk(view["id"], "dev-b", 0, book[:PIECE]),
                   lambda: up.complete(view["id"], "dev-b"),
                   lambda: up.cancel(view["id"], "dev-b")):
        with pytest.raises(UploadError) as err:
            action()
        assert err.value.status == 404, "another device's upload is not even revealed"
    assert up.list("dev-b") == []
    assert [u["id"] for u in up.list("dev-a")] == [view["id"]]
    # an administrator can see and cancel any
    assert up.get(view["id"], "dev-b", admin=True)["id"] == view["id"]
    up.cancel(view["id"], "dev-b", admin=True)
    assert up.list("dev-a") == []


def test_upload_ids_cannot_name_other_files(lib):
    for bad in ("../../x", "upl_../x", "..", "library.db", "UPL_ABCDEF", ""):
        with pytest.raises(UploadError) as err:
            lib.uploads.get(bad, "dev-a")
        assert err.value.status == 404


# ================================================================================================ duplicates
def test_a_book_already_in_the_library_is_reported_not_stored_twice(app, lib, book):
    first, _ = send(lib, book)
    assert first["status"] == "done"
    second, _ = send(lib, book, name="Biology 2e (copy).pdf")
    assert second["status"] == "done" and second["options"]["duplicate"] is True
    assert second["doc_id"] == first["doc_id"]
    assert len(lib.store.docs()) == 1
    assert spool_files(lib) == []
    # when the client knows the book's hash, it is told before sending a single byte
    told = lib.uploads.create(device="dev-a", filename="again.pdf", size=len(book), sha256=sha(book))
    assert told["duplicate"] is True and told["doc_id"] == first["doc_id"] and "id" not in told
    # and the same name and size are pointed out as a likely second copy
    maybe = lib.uploads.create(device="dev-a", filename="Biology 2e.pdf", size=len(book))
    assert maybe["possible_duplicate"]["id"] == first["doc_id"]


# ================================================================================================ ending and expiry
def test_cancelling_removes_the_data(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    assert spool_files(lib) == [f"{view['id']}.part"]
    up.cancel(view["id"], "dev-a")
    assert spool_files(lib) == [] and up.list("dev-a") == []


def test_abandoned_uploads_expire_but_not_while_a_piece_is_being_written(lib, book):
    up = lib.uploads
    old = up.create(device="dev-a", filename="old.pdf", size=len(book))
    busy = up.create(device="dev-a", filename="busy.pdf", size=len(book))
    fresh = up.create(device="dev-a", filename="fresh.pdf", size=len(book))
    for upload in (old, busy):
        up.write_chunk(upload["id"], "dev-a", 0, book[:PIECE])
        lib.store.update_upload(upload["id"], expires="2000-01-01T00:00:00Z")
    with up.chunk(busy["id"], "dev-a", PIECE) as piece:
        piece.write(book[PIECE:2 * PIECE])
        assert up.cleanup() == 1  # only "old": a piece of "busy" is being written right now
    ids = {u["id"] for u in up.list("dev-a")}
    assert old["id"] not in ids and busy["id"] in ids and fresh["id"] in ids
    assert f"{old['id']}.part" not in spool_files(lib)


def test_writing_a_piece_keeps_an_upload_alive(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    lib.store.update_upload(view["id"], expires="2001-01-01T00:00:00Z")
    up.write_chunk(view["id"], "dev-a", 0, book[:PIECE])
    assert lib.store.upload(view["id"])["expires"] > iso()  # moved forward from the past
    assert up.cleanup() == 0


def test_a_restart_during_the_check_resumes_the_check(app, lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    for offset, piece in pieces(book):
        up.write_chunk(view["id"], "dev-a", offset, piece)
    lib.store.update_upload(view["id"], status="verifying")  # SYNAPSE stopped while it was checking the file
    assert up.recover() == [view["id"]]
    for _ in range(100):
        state = lib.store.upload(view["id"])
        if state["status"] != "verifying":
            break
        time.sleep(0.1)
    assert state["status"] == "done", state
    assert lib.store.doc(state["doc_id"])["sha256"] == sha(book)


def test_a_check_whose_data_is_gone_fails_with_a_message(lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    lib.store.update_upload(view["id"], status="verifying", received=len(book))
    up.recover()
    state = lib.store.upload(view["id"])
    assert state["status"] == "failed" and "again" in state["error"]


def test_a_failure_outside_the_file_keeps_the_data_so_it_can_be_retried(lib, book, monkeypatch):
    """The system will not move the finished file just now (on Windows an antivirus scan can hold it): nothing is
    wrong with the book, so a 2 GB upload must not have to be sent again."""
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    for offset, piece in pieces(book):
        up.write_chunk(view["id"], "dev-a", offset, piece)
    real_replace = os.replace

    def locked(src, dst):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")

    monkeypatch.setattr(os, "replace", locked)
    failed = up.complete(view["id"], "dev-a", wait=True)
    assert failed["status"] == "failed" and "could not be stored" in failed["error"]
    assert spool_files(lib) == [f"{view['id']}.part"], "the data is kept: nothing is wrong with the file"
    assert lib.store.docs() == [], "no half-registered book"
    monkeypatch.setattr(os, "replace", real_replace)
    retried = up.complete(view["id"], "dev-a", wait=True)  # without sending anything again
    assert retried["status"] == "done"
    assert lib.path_of(lib.store.doc(retried["doc_id"])).read_bytes() == book


def test_a_limit_lowered_after_the_upload_began_fails_it_but_keeps_the_data(app, lib, book):
    up = lib.uploads
    view = up.create(device="dev-a", filename="b.pdf", size=len(book))
    for offset, piece in pieces(book):
        up.write_chunk(view["id"], "dev-a", offset, piece)
    app.config.library.max_document_gb = 0.00001  # about 10 KB
    failed = up.complete(view["id"], "dev-a", wait=True)
    assert failed["status"] == "failed" and "limit" in failed["error"]
    assert spool_files(lib) == [f"{view['id']}.part"]
    app.config.library.max_document_gb = 4.0
    assert up.complete(view["id"], "dev-a", wait=True)["status"] == "done"


# ================================================================================================ memory
def test_memory_does_not_grow_with_the_size_of_the_file(app, lib, monkeypatch):
    """A 48 MB file is sent in 1 MB pieces, hashed and filed: the peak extra memory is a few megabytes, not 48."""
    mib = 1024 * 1024
    monkeypatch.setattr(UploadManager, "chunk_size", property(lambda self: mib))
    block = b"x" * mib
    head = b"%PDF-1.4\n"
    total = 48 * mib
    up = lib.uploads
    view = up.create(device="dev-a", filename="huge.pdf", size=total)
    tracemalloc.start()
    try:
        for n in range(total // mib):
            piece = head + block[len(head):] if n == 0 else block
            up.write_chunk(view["id"], "dev-a", n * mib, piece)
        done = up.complete(view["id"], "dev-a", wait=True)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert done["status"] == "done", done
    assert peak < 16 * mib, f"peak {peak / mib:.1f} MiB while handling a {total // mib} MiB file"
    stored = lib.path_of(lib.store.doc(done["doc_id"]))
    assert os.path.getsize(stored) == total
