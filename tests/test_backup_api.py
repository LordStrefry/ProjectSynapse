"""Backup, restore, archive, import and export over the web API: admin-only, confirmed, audited."""

import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse_os.server import create_app
from tests.test_server import BASE, CSRF, pair

LIMITED = ["read", "write", "ask", "voice"]


@pytest.fixture()
def api(app, tmp_path):
    with TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE) as client:
        yield client


def admin(api) -> dict:
    return {**pair(api), **CSRF}


def audit_actions(app) -> list[str]:
    return [r["action"] for r in app.db.query("SELECT action FROM audit_log ORDER BY id")]


def test_backup_routes_need_an_admin_device(api, app):
    assert api.get("/api/backups").status_code == 401
    phone = {**pair(api, scopes=LIMITED, name="Phone"), **CSRF}
    for method, path, body in (("get", "/api/backups", None), ("post", "/api/backups", {}),
                               ("post", "/api/export", {}), ("get", "/api/downloads/synapse-export-x.zip", None)):
        kwargs = {"headers": phone} | ({"json": body} if body is not None else {})
        assert getattr(api, method)(path, **kwargs).status_code == 403, path
    r = api.post("/api/backups/import", content=b"PK\x03\x04", headers={**phone, "Content-Type": "application/zip"})
    assert r.status_code == 403

    # Every device sees whether backups are running, but not where they are stored.
    shown = api.get("/api/status", headers=phone).json()["backup"]
    assert set(shown) == {"enabled", "snapshots", "next_due", "latest", "busy", "last_error"}
    assert shown["snapshots"] == 0 and shown["latest"] is None


def test_backup_and_confirmed_restore(api, app):
    headers = admin(api)
    note = app.notes.create(note_type="concept", title="Dengue serotypes", summary="Four serotypes, DENV-1 to 4.")
    created = api.post("/api/backups", json={"label": "before edits", "wait": True}, headers=headers)
    assert created.status_code == 200, created.text
    snap = created.json()
    listed = api.get("/api/backups", headers=headers).json()
    assert [s["id"] for s in listed["snapshots"]] == [snap["id"]]
    assert listed["status"]["latest"]["id"] == snap["id"]
    assert api.post(f"/api/backups/{snap['id']}/verify", json={"deep": True}, headers=headers).json()["ok"]
    assert api.post("/api/backups/20200101T000000000Z-abcd/verify", json={}, headers=headers).status_code == 404

    path = Path(app.config.vault.path) / note.path
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("Four serotypes", "Edited by mistake"), encoding="utf-8")

    # The first request only describes the restore and hands out a single-use confirmation token.
    first = api.post(f"/api/backups/{snap['id']}/restore", json={"wait": True}, headers=headers)
    assert first.status_code == 409
    detail = first.json()
    assert detail["confirm_required"] and "safety backup" in detail["message"]
    assert "Edited by mistake" in path.read_text(encoding="utf-8"), "nothing changes before confirmation"

    # A token is bound to its action and target: it cannot delete the snapshot instead, and misusing it spends it.
    spent = detail["confirm_token"]
    wrong = api.delete(f"/api/backups/{snap['id']}", params={"confirm_token": spent}, headers=headers)
    assert wrong.status_code == 409
    assert len(api.get("/api/backups", headers=headers).json()["snapshots"]) == 1
    retry = api.post(f"/api/backups/{snap['id']}/restore", json={"wait": True, "confirm_token": spent},
                     headers=headers)
    assert retry.status_code == 409

    token = retry.json()["confirm_token"]
    done = api.post(f"/api/backups/{snap['id']}/restore", json={"wait": True, "confirm_token": token}, headers=headers)
    assert done.status_code == 200, done.text
    result = done.json()
    assert path.read_text(encoding="utf-8") == original
    assert result["safety_snapshot"] and any("Device pairings were not changed" in n for n in result["notes"])
    reused = api.post(f"/api/backups/{snap['id']}/restore", json={"wait": True, "confirm_token": token},
                      headers=headers)
    assert reused.status_code == 409, "confirmation tokens are single-use"
    # The device that asked is still signed in, and the restore can itself be undone.
    snapshots = api.get("/api/backups", headers=headers).json()["snapshots"]
    assert {s["id"] for s in snapshots} == {snap["id"], result["safety_snapshot"]}
    assert "backup-restore" in audit_actions(app)


def test_archive_download_delete_and_import(api, app):
    headers = admin(api)
    app.notes.create(note_type="concept", title="Aedes aegypti", summary="The main dengue vector.")
    snap = api.post("/api/backups", json={"wait": True}, headers=headers).json()

    archived = api.post(f"/api/backups/{snap['id']}/archive", json={"wait": True}, headers=headers)
    assert archived.status_code == 200, archived.text
    info = archived.json()
    assert info["path"] is None, "the server's file system layout is not revealed"
    assert "not encrypted" in info["warning"]
    download = api.get(info["download"], headers=headers)
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(download.content)) as zf:
        assert json.loads(zf.read("synapse-backup.json"))["id"] == snap["id"]
        assert any(n.endswith("Aedes aegypti.md") for n in zf.namelist())

    first = api.delete(f"/api/backups/{snap['id']}", headers=headers)
    assert first.status_code == 409
    token = first.json()["confirm_token"]
    assert api.delete(f"/api/backups/{snap['id']}", params={"confirm_token": token}, headers=headers).status_code == 200
    assert api.get("/api/backups", headers=headers).json()["snapshots"] == []

    upload = {**headers, "Content-Type": "application/zip"}
    imported = api.post("/api/backups/import", content=download.content, headers=upload)
    assert imported.status_code == 200, imported.text
    assert imported.json()["id"] == snap["id"] and imported.json()["already_present"] is False
    assert api.post(f"/api/backups/{snap['id']}/verify", json={"deep": True}, headers=headers).json()["ok"]
    assert api.post("/api/backups/import", content=download.content, headers=upload).json()["already_present"]
    assert api.post("/api/backups/import", content=b"not a zip file", headers=upload).status_code == 400
    assert api.post("/api/backups/import", content=b"", headers=upload).status_code == 400
    assert list(app.paths.uploads_dir.glob("archive-*")) == [], "uploaded archives are not kept"
    actions = audit_actions(app)
    assert {"backup-archive", "backup-delete", "backup-import"} <= set(actions)


def test_export_runs_as_a_job_and_downloads_are_confined(api, app):
    headers = admin(api)
    app.notes.create(note_type="concept", title="Herd immunity threshold", summary="1 - 1/R0 for a simple model.")
    assert api.post("/api/export", json={"max_privacy": "secret"}, headers=headers).status_code == 400
    assert api.post("/api/export", json={"formats": []}, headers=headers).status_code == 400
    assert api.post("/api/export", json={"formats": ["pdf"]}, headers=headers).status_code == 400

    queued = api.post("/api/export", json={"max_privacy": "public", "formats": ["json", "graphml"]}, headers=headers)
    assert queued.status_code == 202
    job_id = queued.json()["job"]
    deadline = time.monotonic() + 30
    while (job := api.get(f"/api/jobs/{job_id}", headers=headers).json())["status"] in ("queued", "running"):
        assert time.monotonic() < deadline, job
        time.sleep(0.05)
    assert job["status"] == "done", job
    result = job["result"]
    assert result["path"] is None and result["download"].startswith("/api/downloads/synapse-export-")
    data = api.get(result["download"], headers=headers)
    assert data.status_code == 200
    root = result["download"].rsplit("/", 1)[1].removesuffix(".zip")
    with zipfile.ZipFile(io.BytesIO(data.content)) as zf:
        names = {n.removeprefix(root + "/") for n in zf.namelist()}
        assert all(n.startswith(root + "/") for n in zf.namelist()), "everything unpacks into one folder"
        assert {"json/notes.json", "graph/knowledge.graphml", "manifest.json"} <= names
        assert not any(n.startswith(("markdown/", "csv/")) for n in names)
    assert "export" in audit_actions(app)

    for name in ("config.json", "..%2Fconfig.zip", ".hidden.zip", "synapse-export-missing.zip"):
        assert api.get(f"/api/downloads/{name}", headers=headers).status_code == 404, name
