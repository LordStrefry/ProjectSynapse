"""Backups: incremental snapshots, restore (and undo), archives for a new computer, retention and purging."""

import json
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest

from synapse_os.backup import BackupBusy, BackupError
from synapse_os.util import iso, utcnow
from tests.conftest import write_note


def vault(app) -> Path:
    return Path(app.config.vault.path)


def make_note(app, title: str, text: str, folder: str = "01 - Knowledge"):
    return app.notes.create(note_type="concept", title=title, summary=text, folder=folder)


def seed(app):
    dengue = make_note(app, "Dengue antibody-dependent enhancement",
                       "Heterologous secondary infection raises the risk of severe dengue.")
    wolbachia = make_note(app, "Wolbachia releases", "wMel releases reduced dengue incidence in Yogyakarta.")
    cid = app.assistant.conversations.create(title="Dengue vaccines")["id"]
    app.assistant.conversations.add_message(cid, "user", "Why was the first dengue vaccine restricted?")
    app.assistant.conversations.add_message(cid, "assistant", "Seronegative recipients had more severe dengue later.")
    app.review.add("possible-duplicate", "Two notes about ADE", "check", dedupe_key="dup:1")
    write_note(app, "12 - Attachments/figure.bin", "binary-ish payload \x00\x01")
    (vault(app) / ".obsidian").mkdir(exist_ok=True)
    (vault(app) / ".obsidian" / "app.json").write_text('{"theme": "obsidian"}', encoding="utf-8")
    (vault(app) / ".obsidian" / "workspace.json").write_text("{}", encoding="utf-8")
    app.indexer.full_scan()
    return dengue, wolbachia, cid


# ------------------------------------------------------------------------------------------ round trip
def test_backup_and_restore_round_trip_with_undo(app):
    dengue, wolbachia, cid = seed(app)
    snap = app.backups.create(label="before experiments")
    assert snap["stats"]["files"] >= 4 and snap["tables"]["messages"] == 2
    manifest = app.backups.get(snap["id"])
    paths = {e["path"] for e in manifest["entries"]}
    assert f"vault/{dengue.path}" in paths and "vault/.obsidian/app.json" in paths
    assert "vault/.obsidian/workspace.json" not in paths  # volatile Obsidian UI state
    assert "config/config.json" in paths and any(p.startswith("state/messages/") for p in paths)
    assert not any(p.startswith(("state/devices", "state/pairing_codes", "state/notes")) for p in paths)
    assert app.backups.verify(snap["id"], deep=True)["ok"]

    # Things go wrong after the backup: an edit, a deletion, a new note and a new conversation.
    dengue_file = vault(app) / dengue.path
    original = dengue_file.read_text(encoding="utf-8")
    dengue_file.write_text(original.replace("severe dengue", "nothing at all"), encoding="utf-8")
    (vault(app) / wolbachia.path).unlink()
    newer = make_note(app, "Chikungunya", "Written after the backup.")
    app.assistant.conversations.create(title="Later conversation")
    app.indexer.full_scan()

    result = app.backups.restore(snap["id"])
    assert result["files"]["replaced"] >= 1 and result["files"]["moved_to_trash"] >= 1
    assert dengue_file.read_text(encoding="utf-8") == original
    assert (vault(app) / wolbachia.path).exists() and not (vault(app) / newer.path).exists()
    titles = [c["title"] for c in app.db.query("SELECT title FROM conversations")]
    assert titles == ["Dengue vaccines"]
    # Derived data was rebuilt from the restored vault; message search works again.
    hits = app.search.search("Yogyakarta wMel", limit=3)["results"]
    assert hits and hits[0]["id"] == wolbachia.id
    assert app.db.scalar("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'seronegative'") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM review_items WHERE dedupe_key = 'dup:1'") == 1
    # Nothing was lost: the replaced and extra files are in SYNAPSE's trash, and the restore can be undone.
    trashed = [p.name for p in app.paths.trash_dir.rglob("*.md")]
    assert any("Chikungunya" in name for name in trashed)
    undo = app.backups.restore(result["safety_snapshot"])
    assert (vault(app) / newer.path).exists() and not (vault(app) / wolbachia.path).exists()
    assert undo["safety_snapshot"]
    assert app.db.one("SELECT * FROM audit_log WHERE action = 'backup-restore'") is not None


def test_backups_are_incremental(app, monkeypatch):
    seed(app)
    first = app.backups.create()
    reads = []
    original = app.backups._put_stream

    def counting(reader, *, compress):
        reads.append(getattr(reader, "name", "<state>"))
        return original(reader, compress=compress)

    monkeypatch.setattr(app.backups, "_put_stream", counting)
    second = app.backups.create()
    assert not [r for r in reads if r != "<state>"]  # unchanged files are not even re-read
    assert second["stats"]["files"] == first["stats"]["files"]
    assert second["stats"]["new_objects"] <= 1  # at most a changed log chunk

    make_note(app, "Zika", "Congenital Zika syndrome.")
    third = app.backups.create()
    file_reads = [r for r in reads if r != "<state>"]
    assert len(file_reads) == 1 and file_reads[0].endswith(".md")
    assert third["stats"]["files"] == first["stats"]["files"] + 1


def test_restore_keeps_devices_logs_and_guarded_settings(app):
    seed(app)
    app.config.ui.reduced_motion = True
    app.config.cost.zero_cost_mode = False  # pretend metered use was allowed when the backup was taken
    app.save_config()
    snap = app.backups.create()
    app.config.ui.reduced_motion = False
    app.config.cost.zero_cost_mode = True
    app.save_config()
    app.db.execute("INSERT INTO devices(id, name, token_hash, scopes, created) VALUES('dev_new', 'Phone', 'h', "
                   "'[\"read\"]', ?)", (iso(),))
    app.sentinel.audit("user", "after-backup", "x", "")

    result = app.backups.restore(snap["id"])
    assert app.config.ui.reduced_motion is True  # ordinary settings come back
    assert app.config.cost.zero_cost_mode is True  # never silently re-enables billing
    assert any(k["setting"] == "cost.zero_cost_mode" for k in result["config"]["kept_current"])
    assert app.db.one("SELECT * FROM devices WHERE id = 'dev_new'") is not None  # pairings untouched
    assert app.db.one("SELECT * FROM audit_log WHERE action = 'after-backup'") is not None  # log kept
    assert "kept" in str(result["records"]["audit_log"])


# ------------------------------------------------------------------------------------------ safety
def test_incomplete_backup_is_refused_without_changes(app):
    dengue, _w, _c = seed(app)
    snap = app.backups.create()
    entry = next(e for e in app.backups.get(snap["id"])["entries"] if e["path"] == f"vault/{dengue.path}")
    app.backups._object_path(entry["sha256"]).unlink()
    (vault(app) / dengue.path).write_text("edited", encoding="utf-8")
    assert not app.backups.verify(snap["id"])["ok"]
    with pytest.raises(BackupError, match="incomplete"):
        app.backups.restore(snap["id"])
    assert (vault(app) / dengue.path).read_text(encoding="utf-8") == "edited"


def test_damaged_object_is_detected(app):
    seed(app)
    snap = app.backups.create()
    entry = next(e for e in app.backups.get(snap["id"])["entries"] if e["path"].endswith("figure.bin"))
    path = app.backups._object_path(entry["sha256"])
    path.write_bytes(b"tampered")
    report = app.backups.verify(snap["id"], deep=True)
    assert not report["ok"] and report["damaged"]


def test_interrupted_backup_leaves_no_snapshot(app, monkeypatch):
    seed(app)
    good = app.backups.create()
    make_note(app, "Measles", "R0 of 12 to 18.")
    original = app.backups._put_stream
    calls = {"n": 0}

    def failing(reader, *, compress):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return original(reader, compress=compress)

    monkeypatch.setattr(app.backups, "_put_stream", failing)
    snap = app.backups.create()  # an unreadable file is recorded as skipped, not fatal
    assert snap["skipped"]
    monkeypatch.setattr(app.backups, "_dump_state", lambda stats: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        app.backups.create()
    ids = [s["id"] for s in app.backups.list()]
    assert ids == [snap["id"], good["id"]]
    assert not (app.backups.root / ".lock").exists()
    for sid in ids:
        assert app.backups.verify(sid)["ok"]


def test_skipped_files_are_left_alone_on_restore(app):
    dengue, _w, _c = seed(app)
    snap = app.backups.create()
    manifest = app.backups.get(snap["id"])
    path = f"vault/{dengue.path}"
    manifest["entries"] = [e for e in manifest["entries"] if e["path"] != path]
    manifest["skipped"] = [path]
    app.backups._write_manifest(manifest)
    app.backups.restore(snap["id"])
    assert (vault(app) / dengue.path).exists()


def test_backup_lock(app):
    seed(app)
    app.backups.root.mkdir(parents=True, exist_ok=True)
    lock = app.backups.root / ".lock"
    lock.write_text(json.dumps({"pid": 2 ** 22 + 12345, "what": "backup"}), encoding="utf-8")
    assert app.backups.create()["id"]  # the owner of that lock is gone: stale, replaced
    import os

    lock.write_text(json.dumps({"pid": os.getpid(), "what": "restore"}), encoding="utf-8")
    with pytest.raises(BackupBusy):
        app.backups.create()
    lock.unlink()


def test_backup_folder_inside_vault_is_not_backed_up(app):
    seed(app)
    app.config.backup.directory = str(vault(app) / "Backups")
    snap = app.backups.create()
    assert app.backups.status()["inside_vault"]
    assert not [e for e in app.backups.get(snap["id"])["entries"] if e["path"].startswith("vault/Backups/")]


# ------------------------------------------------------------------------------------------ archives
def test_archive_moves_everything_to_a_new_computer(app, tmp_path):
    from synapse_os.app import Synapse
    from synapse_os.config import SynapseConfig

    dengue, _w, _c = seed(app)
    snap = app.backups.create()
    archive = tmp_path / "synapse-archive.zip"
    info = app.backups.archive(snap["id"], archive)
    assert info["bytes"] > 0 and "not encrypted" in info["warning"]
    with zipfile.ZipFile(archive) as zf:
        assert f"vault/{dengue.path}" in zf.namelist()  # readable without SYNAPSE
        assert "README.txt" in zf.namelist()

    cfg = SynapseConfig()
    cfg.vault.path = str(tmp_path / "new-vault")
    cfg.vault.watch = False
    cfg.providers.ollama.enabled = False
    cfg.backup.enabled = False
    other = Synapse(tmp_path / "new-home", cfg)
    other.startup(watch=False, background=False)
    try:
        imported = other.backups.import_archive(archive)
        assert imported["id"] == snap["id"] and not imported["already_present"]
        result = other.backups.restore(snap["id"])
        assert result["safety_snapshot"] is None or isinstance(result["safety_snapshot"], str)
        assert (Path(cfg.vault.path) / dengue.path).read_text(encoding="utf-8") == \
            (vault(app) / dengue.path).read_text(encoding="utf-8")
        assert other.config.vault.path == cfg.vault.path  # the new computer's vault location is kept
        assert other.db.scalar("SELECT COUNT(*) FROM messages") == 2
        assert other.db.scalar("SELECT COUNT(*) FROM devices") == 0  # pair devices again
        assert other.notes.get_row(dengue.id)["title"] == dengue.title
    finally:
        other.shutdown()


def _rewrite_zip(src: Path, dest: Path, change) -> None:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w") as zout:
        for item in zin.infolist():
            name, data = change(item.filename, zin.read(item.filename))
            zout.writestr(name, data)


def test_tampered_or_hostile_archives_are_rejected(app, tmp_path):
    dengue, _w, _c = seed(app)
    snap = app.backups.create()
    archive = tmp_path / "a.zip"
    app.backups.archive(snap["id"], archive)

    target = f"vault/{dengue.path}"
    tampered = tmp_path / "tampered.zip"
    _rewrite_zip(archive, tampered, lambda n, d: (n, d.replace(b"severe", b"SEVERE") if n == target else d))
    app.backups.delete(snap["id"])  # the store no longer has these files: import must read them from the zip
    with pytest.raises(BackupError, match="checksum"):
        app.backups.import_archive(tampered)

    def evil(name, data):
        if name == "synapse-backup.json":
            manifest = json.loads(data)
            manifest["entries"][0]["path"] = "vault/../../outside.txt"
            return name, json.dumps(manifest).encode()
        return name, data

    hostile = tmp_path / "hostile.zip"
    _rewrite_zip(archive, hostile, evil)
    with pytest.raises(BackupError, match="unsafe path"):
        app.backups.import_archive(hostile)
    (tmp_path / "junk.zip").write_bytes(b"not a zip")
    with pytest.raises(BackupError):
        app.backups.import_archive(tmp_path / "junk.zip")


# ------------------------------------------------------------------------------------------ retention
def test_retention_keeps_recent_daily_weekly_monthly_and_pinned(app):
    cfg = app.config.backup
    cfg.keep_recent_hours, cfg.keep_daily, cfg.keep_weekly, cfg.keep_monthly = 48, 7, 6, 12
    now = utcnow()
    snaps = [{"id": f"s{i:03d}", "created": iso(now - timedelta(hours=12 * i)), "keep": False} for i in range(400)]
    snaps.append({"id": "pinned", "created": iso(now - timedelta(days=500)), "keep": True})
    keep = app.backups.retained_ids(snaps)
    assert {f"s{i:03d}" for i in range(5)} <= keep  # everything from the last 48 hours
    assert "pinned" in keep  # pinned snapshots always survive
    kept_days = {s["created"][:10] for s in snaps if s["id"] in keep}
    newest_days = sorted({s["created"][:10] for s in snaps}, reverse=True)[:7]
    assert set(newest_days) <= kept_days
    kept_months = {s["created"][:7] for s in snaps if s["id"] in keep and s["id"] != "pinned"}
    assert len(kept_months) == len({s["created"][:7] for s in snaps if s["id"] != "pinned"})  # 200 days < 12 months
    assert len(keep) <= 5 + 7 + 6 + 12 + 1


def test_prune_deletes_unreferenced_objects_only(app):
    seed(app)
    old = app.backups.create()
    make_note(app, "Yellow fever", "17D vaccine.")
    new = app.backups.create()
    manifest = app.backups.get(old["id"])
    manifest["created"] = iso(utcnow() - timedelta(days=400))  # far outside every retention bucket
    app.backups._write_manifest(manifest)
    # Retention counts periods that *have* snapshots, so a long gap never wipes old backups by itself;
    # with one daily slot and no weekly/monthly slots only the newest snapshot remains.
    app.config.backup.keep_recent_hours = 0
    app.config.backup.keep_daily, app.config.backup.keep_weekly, app.config.backup.keep_monthly = 1, 0, 0
    result = app.backups.prune()
    assert old["id"] in result["removed"] and new["id"] not in result["removed"]
    assert app.backups.verify(new["id"], deep=True)["ok"]


def test_scheduled_backup_runs_when_due(app):
    seed(app)
    app.config.backup.enabled = True
    app.config.backup.interval_hours = 24
    first = app.backups.maybe_scheduled_backup()
    assert first and first["reason"] == "scheduled"
    assert app.backups.maybe_scheduled_backup() is None  # not due yet
    status = app.backups.status()
    assert status["snapshots"] == 1 and status["next_due"] and status["stored_bytes"] > 0
    app.config.backup.interval_hours = 0
    assert app.backups.maybe_scheduled_backup()["reason"] == "scheduled"
    app.config.backup.enabled = False
    assert app.backups.maybe_scheduled_backup() is None


# ------------------------------------------------------------------------------------------ deletion
def test_permanent_forgetting_removes_the_note_from_every_backup(app):
    dengue, wolbachia, _c = seed(app)
    text = (vault(app) / dengue.path).read_bytes()
    from synapse_os.util import sha256_bytes

    first = app.backups.create()
    (vault(app) / dengue.path).write_text(text.decode() + "\nMore detail.\n", encoding="utf-8")
    app.indexer.full_scan()
    second = app.backups.create()
    app.db.execute("INSERT INTO learning_events(ts, kind, note_id) VALUES(?, 'quiz', ?)", (iso(), dengue.id))
    third = app.backups.create()

    report = app.memory.forget(dengue.id, permanent=True)
    assert any("backup snapshot" in item for item in report.removed)
    for snap in (first, second, third):
        manifest = app.backups.get(snap["id"])
        assert not [e for e in manifest["entries"] if e["path"] == f"vault/{dengue.path}"]
        for entry in manifest["entries"]:
            if entry["path"].startswith("state/"):
                assert dengue.id not in app.backups.read_object(entry["sha256"]).decode()
        assert app.backups.verify(snap["id"], deep=True)["ok"]
    assert not app.backups.has_object(sha256_bytes(text))  # the content itself is gone from the store
    # Other notes are untouched.
    assert any(e["path"] == f"vault/{wolbachia.path}" for e in app.backups.get(third["id"])["entries"])
