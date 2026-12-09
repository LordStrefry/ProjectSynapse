from pathlib import Path

import pytest

from synapse_os.vault.fs import ConflictError
from tests.conftest import write_note


def counts(app):
    return {t: app.db.scalar(f"SELECT COUNT(*) FROM {t}") for t in ("notes", "links", "claims", "memories", "chunks")}


def test_bootstrap_creates_structure(app):
    vault = Path(app.config.vault.path)
    assert (vault / "01 - Knowledge").is_dir()
    assert (vault / "00 - Command Center/SYNAPSE Home.md").exists()
    assert (vault / ".obsidian/graph.json").exists()
    # Templates are not knowledge
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE path LIKE '11 - Templates/%'") == 0
    assert app.db.one("SELECT * FROM notes WHERE id = 'per_profile'")["privacy"] == "private"


def test_obsidian_edit_is_reflected(app):
    ref = app.notes.create(note_type="concept", title="Dengue Virus", summary="A flavivirus.",
                           frontmatter={"domain": "virology"})
    row = app.db.one("SELECT * FROM notes WHERE id = ?", (ref.id,))
    assert row["title"] == "Dengue Virus" and row["domain"] == "virology"
    # The human edits the file in Obsidian and adds a typed relationship by hand.
    path = Path(app.config.vault.path) / ref.path
    text = path.read_text()
    path.write_text(text + "\n## Relationships\n- transmitted_by:: [[Aedes aegypti]]\n", encoding="utf-8")
    app.indexer.index_path(ref.path)
    link = app.db.one("SELECT * FROM links WHERE src_id = ? AND rel = 'transmitted_by'", (ref.id,))
    assert link is not None and link["status"] == "user"


def test_rename_detected_by_id(app):
    ref = app.notes.create(note_type="concept", title="Wolbachia")
    vault = Path(app.config.vault.path)
    (vault / ref.path).rename(vault / "01 - Knowledge/Wolbachia pipientis.md")
    report = app.indexer.full_scan()
    assert report.renamed == 1 or report.added + report.removed >= 1
    rows = app.db.query("SELECT path FROM notes WHERE id = ?", (ref.id,))
    assert [r["path"] for r in rows] == ["01 - Knowledge/Wolbachia pipientis.md"]


def test_duplicate_id_flagged_as_sync_conflict(app):
    ref = app.notes.create(note_type="concept", title="Serotype")
    vault = Path(app.config.vault.path)
    original = (vault / ref.path).read_text()
    write_note(app, "01 - Knowledge/Serotype (conflicted copy 2026-12-09).md", original + "\nphone edit\n")
    app.indexer.full_scan()
    kinds = [i["kind"] for i in app.review.list()]
    assert "sync-conflict" in kinds
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE title = 'Serotype'") == 2


def test_patch_retries_after_concurrent_edit(app):
    ref = app.notes.create(note_type="concept", title="Plasma Leakage")
    vault = Path(app.config.vault.path)
    calls = {"n": 0}

    def mutate(doc):
        calls["n"] += 1
        if calls["n"] == 1:
            # Simulate the human saving in Obsidian between our read and our write.
            p = vault / ref.path
            p.write_text(p.read_text() + "\n## Notes\nHuman wrote this mid-edit.\n", encoding="utf-8")
        doc.add_claim("Plasma leakage is a hallmark of severe dengue.", status="ai-generated")
        return True

    result = app.notes.patch(ref.id, mutate)
    text = (vault / ref.path).read_text()
    assert result.attempts == 2
    assert "Human wrote this mid-edit." in text
    assert text.count("Plasma leakage is a hallmark") == 1


def test_write_full_requires_matching_hash(app):
    ref = app.notes.create(note_type="concept", title="Viremia")
    with pytest.raises(ConflictError):
        app.notes.write_full(ref.id, "# overwritten", expected_hash="0" * 64)


def test_rebuild_reconstructs_identical_derived_state(app):
    a = app.notes.create(note_type="concept", title="Immunology Basics")
    b = app.notes.create(note_type="concept", title="Antibody")
    app.notes.patch(a.id, lambda d: (d.add_relation("relevant_to", "Antibody", status="accepted"), True)[1])
    app.notes.patch(b.id, lambda d: (d.add_claim("Antibodies bind antigens.", status="user-asserted"), True)[1])
    before = counts(app)
    links_before = sorted((r["src_id"], r["dst_id"], r["rel"]) for r in app.db.query("SELECT * FROM links"))
    app.indexer.rebuild()
    assert counts(app) == before
    links_after = sorted((r["src_id"], r["dst_id"], r["rel"]) for r in app.db.query("SELECT * FROM links"))
    assert links_after == links_before
    assert app.db.one("SELECT dst_id FROM links WHERE src_id = ? AND rel = 'relevant_to'", (a.id,))["dst_id"] == b.id


def test_deleted_file_removes_derived_records(app):
    ref = app.notes.create(note_type="concept", title="Temporary Concept")
    app.notes.patch(ref.id, lambda d: (d.add_claim("Temporary claim.", status="user-asserted"), True)[1])
    (Path(app.config.vault.path) / ref.path).unlink()
    app.indexer.full_scan()
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE id = ?", (ref.id,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM claims WHERE note_id = ?", (ref.id,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM claims_fts WHERE text LIKE 'Temporary%'") == 0


def test_lazy_id_assignment_on_first_write(app):
    write_note(app, "01 - Knowledge/Hand Written.md", "# Hand Written\n\nNo frontmatter here.\n")
    app.indexer.full_scan()
    row = app.db.one("SELECT * FROM notes WHERE title = 'Hand Written'")
    assert row["has_id"] == 0
    app.notes.patch(row["id"], lambda d: (d.add_claim("Added by SYNAPSE.", status="ai-generated"), True)[1])
    text = (Path(app.config.vault.path) / "01 - Knowledge/Hand Written.md").read_text()
    assert text.startswith("---\nid: " + row["id"]) and "No frontmatter here." in text
