"""Bulk ingestion: ZIP archives, folders and folder uploads, their limits, EPUB books, and the slower analysis pass."""

import io
import os
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse_os.ingest import IngestError
from synapse_os.ingest.bulk import BulkRefused, safe_name
from tests.test_nocturne import IDLE

PAPER_A = """# Antibody-dependent enhancement in dengue

Secondary infection with a heterologous dengue serotype is associated with a higher risk of severe dengue.
Non-neutralizing antibodies can facilitate viral entry into Fc gamma receptor bearing cells.
"""
PAPER_B = """# Wolbachia and dengue transmission

Releases of Wolbachia-infected Aedes aegypti mosquitoes were followed by fewer reported dengue cases in trial areas.
"""


def epub_bytes(chapters, *, drm=False, title="Open Immunology"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:'
                   'tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type='
                   '"application/oebps-package+xml"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="text/ch{i}.xhtml" media-type="application/xhtml+xml"/>'
                        for i in range(len(chapters)))
        spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
        z.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version='
                   '"3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{title}</dc:title><dc:creator>A. Author</dc:creator><dc:identifier>urn:isbn:978-1-'
                   f'947172-00-0</dc:identifier><dc:language>en</dc:language></metadata><manifest>{items}</manifest>'
                   f'<spine>{spine}</spine></package>')
        for i, c in enumerate(chapters):
            z.writestr(f"OEBPS/text/ch{i}.xhtml", f"<html><body><h1>Chapter {i + 1}</h1><p>{c}</p></body></html>")
        if drm:
            z.writestr("META-INF/encryption.xml", '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:'
                       'container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:Encryption'
                       'Method Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></enc:EncryptedData>'
                       '</encryption>')
    return b.getvalue()


def zip_bytes(members: dict[str, bytes], *, links: tuple[str, ...] = (), encrypted: tuple[str, ...] = ()) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if name in links:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, data)
    raw = bytearray(b.getvalue())
    for name in encrypted:  # set the "encrypted" flag on that member's headers
        for header in (b"PK\x03\x04", b"PK\x01\x02"):
            start = 0
            while (pos := raw.find(header, start)) != -1:
                offset = 6 if header == b"PK\x03\x04" else 8
                name_at = 30 if header == b"PK\x03\x04" else 46
                if raw[pos + name_at:pos + name_at + len(name)] == name.encode():
                    raw[pos + offset] |= 0x1
                start = pos + 4
    return bytes(raw)


@pytest.fixture()
def noc(app):
    svc = app.nocturne
    svc.sensors.read = lambda fresh=False: IDLE
    return svc


def test_member_names_cannot_leave_the_archive():
    assert safe_name("papers/a.pdf") == "papers/a.pdf"
    assert safe_name("./papers//a.pdf") == "papers/a.pdf"
    assert safe_name("papers\\sub\\a.pdf") == "papers/sub/a.pdf"
    for bad in ("../evil.txt", "a/../../evil.txt", "/etc/passwd", "C:\\Windows\\x.txt", "a\x00b.txt", "", "x/\x07.md"):
        assert safe_name(bad) is None, bad


def test_an_archive_is_ingested_quickly_with_every_member_screened(app, noc):
    data = zip_bytes({
        "library/ade.md": PAPER_A.encode(),
        "library/wolbachia.txt": PAPER_B.encode(),
        "library/copy-of-ade.md": PAPER_A.encode(),
        "library/book.epub": epub_bytes(["Antibodies bind antigens.", "T cells recognise peptides."]),
        "../outside.md": b"# Escaped\n\nThis must not be read.",
        "library/setup.exe": b"MZ" + b"\0" * 100,
        "library/inner.zip": zip_bytes({"x.md": b"# Inner"}),
        "library/data.xyz": b"something",
        "library/empty.md": b"",
        "library/link.md": b"../../secret",
        "library/locked.md": b"# Locked\n\nsecret",
        "__MACOSX/library/._ade.md": b"junk",
        "library/.DS_Store": b"junk",
    }, links=("library/link.md",), encrypted=("library/locked.md",))
    out = app.ingest.bulk.ingest_archive(data, "library.zip", analyze=True, when="now")
    items = {i["name"]: i for i in out["items"]}
    assert out["status"] == "batch" and out["batch_status"] == "done"
    assert items["library/ade.md"]["status"] == "created" and items["library/wolbachia.txt"]["status"] == "created"
    assert items["library/book.epub"]["status"] == "created" and items["library/book.epub"]["kind"] == "epub"
    assert items["library/copy-of-ade.md"]["status"] == "duplicate"
    assert items["../outside.md"]["status"] == "skipped" and "outside the archive" in items["../outside.md"]["message"]
    assert "never opened" in items["library/setup.exe"]["message"]
    assert "Archives inside" in items["library/inner.zip"]["message"]
    assert "not supported" in items["library/data.xyz"]["message"]
    assert "empty" in items["library/empty.md"]["message"]
    assert "Links are not followed" in items["library/link.md"]["message"]
    assert "password-protected" in items["library/locked.md"]["message"]
    assert not any("MACOSX" in n or "DS_Store" in n for n in items), "system clutter is ignored silently"
    assert out["counts"]["created"] == 3 and out["counts"]["duplicate"] == 1
    assert not (Path(app.config.vault.path).parent / "outside.md").exists()

    # the quick pass used no model and no online look-up, and marked the documents for the slower pass
    rows = app.db.query("SELECT pass, batch_id, mime FROM ingested_files WHERE batch_id = ?", (out["id"],))
    assert sorted(r["pass"] for r in rows) == ["quick", "quick", "quick"]
    assert out["awaiting_analysis"] == 3 and out["task"]["state"] == "queued"
    task = noc.store.require(out["task"]["id"])
    assert task["kind"] == "analyze" and task["queue"] == "background" and task["origin_ref"] == out["id"]
    assert app.db.scalar("SELECT COUNT(*) FROM transmissions") == 0, "nothing left the computer"

    # the same archive again: every document is a duplicate and no new analysis is queued
    again = app.ingest.bulk.ingest_archive(data, "library.zip", analyze=True, when="now")
    assert again["counts"].get("created", 0) == 0 and again["task"] is None


def test_the_slower_pass_analyses_each_document_and_resumes(app, noc, monkeypatch):
    data = zip_bytes({"a.md": PAPER_A.encode(), "b.md": PAPER_B.encode()})
    out = app.ingest.bulk.ingest_archive(data, "two.zip", analyze=True, when="now")
    task_id = out["task"]["id"]
    real, calls = app.ingest.reprocess, []

    def reprocess_then_pause(ingest_id, **kw):
        calls.append(ingest_id)
        result = real(ingest_id, **kw)
        if len(calls) == 1:
            noc.action(task_id, "pause")  # you pause the task while it works on the first document
        return result

    monkeypatch.setattr(app.ingest, "reprocess", reprocess_then_pause)
    noc.run_pending()
    paused = noc.store.require(task_id)
    assert paused["state"] == "paused" and len(calls) == 1
    assert sum(1 for k in paused["checkpoint"]["stages"] if k.startswith("doc:")) == 1, "the first is checkpointed"
    noc.action(task_id, "resume")
    ran = noc.run_pending()
    assert [r["task"] for r in ran] == [task_id]
    assert len(calls) == 2 and len(set(calls)) == 2, "the resumed task did not redo the first document"
    task = noc.store.require(task_id)
    assert task["state"] in ("completed", "flagged"), task["message"]
    stages = task["checkpoint"]["stages"]
    assert sum(1 for k in stages if k.startswith("doc:")) == 2
    assert all(v["status"] == "analysed" for k, v in stages.items() if k.startswith("doc:"))
    assert app.db.scalar("SELECT COUNT(*) FROM ingested_files WHERE batch_id = ? AND pass = 'full'", (out["id"],)) == 2
    assert app.ingest.bulk.get(out["id"])["awaiting_analysis"] == 0
    notes = [e["message"] for e in noc.store.events(task["id"]) if e["kind"] == "note"]
    assert any("Analysed 2 of 2 document(s)" in m for m in notes)


def test_archive_limits_refuse_bombs_and_oversized_batches(app):
    bomb = zip_bytes({"zeros.txt": b"0" * (4 * 1024 * 1024), "ok.md": PAPER_A.encode()})
    out = app.ingest.bulk.ingest_archive(bomb, "bomb.zip", analyze=False)
    items = {i["name"]: i for i in out["items"]}
    assert items["zeros.txt"]["status"] == "skipped" and "zip bomb" in items["zeros.txt"]["message"]
    assert items["ok.md"]["status"] == "created"

    app.config.ingest.max_files = 2
    with pytest.raises(BulkRefused, match="limit for one batch is 2"):
        app.ingest.bulk.ingest_archive(zip_bytes({f"{i}.md": b"# x" for i in range(3)}), "many.zip")
    app.config.ingest.max_files = 2000
    app.config.ingest.max_total_mb = 1
    with pytest.raises(BulkRefused, match="add up to"):
        app.ingest.bulk.ingest_archive(zip_bytes({"big.txt": b"a b c " * 400_000}), "big.zip")
    with pytest.raises(IngestError, match="not a ZIP"):
        app.ingest.bulk.ingest_archive(b"not a zip at all", "fake.zip")


def test_a_folder_is_read_without_links_hidden_folders_or_the_vault(app, tmp_path, noc):
    folder = tmp_path / "papers"
    (folder / "sub").mkdir(parents=True)
    (folder / ".hidden").mkdir()
    (folder / "a.md").write_text(PAPER_A, encoding="utf-8")
    (folder / "sub" / "b.md").write_text(PAPER_B, encoding="utf-8")
    (folder / ".hidden" / "c.md").write_text("# Hidden\n\nnot read", encoding="utf-8")
    (folder / "tool.bat").write_text("echo hi", encoding="utf-8")
    try:
        os.symlink(tmp_path / "home", folder / "link-to-home")
        os.symlink(folder / "a.md", folder / "a-link.md")
        links = True
    except OSError:  # symlinks need extra rights on Windows
        links = False
    out = app.ingest.bulk.ingest_folder(folder, analyze=False)
    items = {i["name"]: i for i in out["items"]}
    assert items["a.md"]["status"] == "created" and items["sub/b.md"]["status"] == "created"
    assert not any(n.startswith(".hidden") for n in items)
    assert items["tool.bat"]["status"] == "skipped"
    if links:
        assert items["a-link.md"]["message"] == "Links are not followed."
        assert not any(n.startswith("link-to-home") for n in items)
    assert out["task"] is None and out["awaiting_analysis"] == 2, "analysis was not requested"
    kept = sorted(p.name for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
    assert kept == ["a.md", "b.md", "c.md", "tool.bat"], "the folder is only read, never changed"

    shallow = app.ingest.bulk.ingest_folder(folder, recursive=False, analyze=False)
    assert "sub/b.md" not in {i["name"] for i in shallow["items"]}
    with pytest.raises(IngestError, match="inside your SYNAPSE vault"):
        app.ingest.bulk.ingest_folder(Path(app.config.vault.path) / "01 - Knowledge")
    with pytest.raises(IngestError, match="No such folder"):
        app.ingest.bulk.ingest_folder(tmp_path / "missing")


def test_epub_books_are_read_by_chapter_and_drm_is_refused(app):
    r = app.ingest.ingest_bytes(epub_bytes(["Antibodies bind antigens.", "T cells recognise peptides on MHC."]),
                                "immunology.epub", use_ai=False, lookup_metadata=False)
    assert r.status == "created" and r.kind == "epub"
    text = (app.fs.root / r.note["path"]).read_text(encoding="utf-8")
    assert "Open Immunology" in text and "T cells recognise peptides on MHC." in text
    with pytest.raises(IngestError, match="DRM"):
        app.ingest.ingest_bytes(epub_bytes(["x"], drm=True, title="Locked"), "locked.epub")


def test_archive_and_folder_uploads_through_the_api(app, tmp_path, noc):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    client = TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)
    writer = {**pair(client, scopes=["read", "write"], name="Desk"), **CSRF}
    other = {**pair(client, scopes=["read", "write"], name="Phone"), **CSRF}
    archive = zip_bytes({"a.md": PAPER_A.encode(), "b.md": PAPER_B.encode()})
    res = client.post("/api/ingest/upload", params={"filename": "pair.zip", "wait": "true", "analyze_when": "now"},
                      content=archive, headers={**writer, "Content-Type": "application/octet-stream"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "batch" and body["counts"] == {"created": 2} and body["task"]["state"] == "queued"

    # a folder upload: open a batch, send each file, close it
    start = client.post("/api/ingest/batches", json={"source": "Reading list", "files": 2, "size": 400},
                        headers=writer).json()
    batch = start["batch"]
    up = client.post("/api/ingest/upload", params={"filename": "reading/c.md", "batch": batch},
                     content=b"# Vector competence\n\nAedes aegypti transmits dengue virus.",
                     headers={**writer, "Content-Type": "application/octet-stream"})
    assert up.status_code == 200 and up.json()["item"]["status"] == "created"
    skipped = client.post("/api/ingest/upload", params={"filename": "reading/run.exe", "batch": batch},
                          content=b"MZ", headers={**writer, "Content-Type": "application/octet-stream"})
    assert skipped.json()["item"]["status"] == "skipped"
    stolen = client.post("/api/ingest/upload", params={"filename": "x.md", "batch": batch}, content=b"# X",
                         headers={**other, "Content-Type": "application/octet-stream"})
    assert stolen.status_code == 403
    done = client.post(f"/api/ingest/batches/{batch}/finish", json={"analyze": False}, headers=writer).json()
    assert done["batch_status"] == "done" and done["counts"] == {"created": 1, "skipped": 1} and done["task"] is None
    closed = client.post("/api/ingest/upload", params={"filename": "late.md", "batch": batch}, content=b"# Late",
                         headers={**writer, "Content-Type": "application/octet-stream"})
    assert closed.status_code == 400
    assert client.post("/api/ingest/batches", json={"source": "Huge", "files": 10_000, "size": 1},
                       headers=writer).status_code == 400
    listed = client.get("/api/ingest/batches", headers=writer).json()["batches"]
    assert {b["id"] for b in listed} >= {batch, body["id"]} and "items" not in listed[0]
    assert client.get("/api/ingest/batches/bat_missing", headers=writer).status_code == 404


def test_forgetting_a_note_removes_its_title_from_batch_records(app):
    out = app.ingest.bulk.ingest_archive(zip_bytes({"a.md": PAPER_A.encode()}), "one.zip", analyze=False)
    item = out["items"][0]
    assert item["note_title"]
    app.memory.forget(item["note_id"], permanent=True)
    after = app.ingest.bulk.get(out["id"])["items"][0]
    assert after["status"] == "removed" and after["note_title"] is None and after["note_id"] is None
    raw = app.db.scalar("SELECT items FROM ingest_batches WHERE id = ?", (out["id"],))
    assert item["note_title"] not in raw
