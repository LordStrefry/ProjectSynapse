"""Portable export: Markdown, JSON, CSV and GraphML, with the privacy filter applied to every format."""

import csv
import io
import json
import zipfile

import networkx as nx
import pytest

from synapse_os.export import export_knowledge
from tests.conftest import write_note


def note(rel, title, privacy, body, note_id):
    return (f"---\nid: {note_id}\ntitle: {title}\ntype: concept\nprivacy: {privacy}\n---\n# {title}\n\n{body}\n")


@pytest.fixture()
def vault_with_classes(app):
    write_note(app, "01 - Knowledge/Dengue.md", note(
        "01 - Knowledge/Dengue.md", "Dengue", "public",
        "Linked to [[Vector control]] and [[Cohort participants list]]. ![[dengue-map.png]]", "knw_dengue"))
    write_note(app, "01 - Knowledge/Vector control.md", note(
        "01 - Knowledge/Vector control.md", "Vector control", "private", "Larval source management.", "knw_vector"))
    write_note(app, "07 - Personal/Cohort participants list.md", note(
        "07 - Personal/Cohort participants list.md", "Cohort participants list", "restricted",
        "Site roster for the confidential cohort. ![[roster-scan.png]]", "knw_secret"))
    write_note(app, "12 - Attachments/dengue-map.png", "map")
    write_note(app, "12 - Attachments/roster-scan.png", "roster")
    write_note(app, "11 - Templates/Concept.md", "# {{title}}\n")
    app.indexer.full_scan()
    return app


def members(path):
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_default_export_leaves_restricted_material_out_of_every_format(vault_with_classes, tmp_path):
    app = vault_with_classes
    total = app.db.scalar("SELECT COUNT(*) FROM notes")  # includes the vault's own system notes
    result = export_knowledge(app, tmp_path / "export.zip")
    assert result["counts"]["notes"] == total - 1 and result["excluded"]["notes"] == 1
    files = members(tmp_path / "export.zip")
    names = set(files)
    assert "export/markdown/01 - Knowledge/Dengue.md" in names
    assert "export/markdown/12 - Attachments/dengue-map.png" in names
    assert "export/markdown/11 - Templates/Concept.md" in names
    assert not [n for n in names if "Cohort participants" in n or "roster-scan" in n]
    for name, data in files.items():  # not even the name of the restricted note may leak
        assert b"Cohort participants" not in data and b"knw_secret" not in data, name

    dengue_md = files["export/markdown/01 - Knowledge/Dengue.md"].decode()
    assert "(excluded note)" in dengue_md and "[[Vector control]]" in dengue_md and "![[dengue-map.png]]" in dengue_md
    notes = json.loads(files["export/json/notes.json"])
    assert {"knw_dengue", "knw_vector"} <= {n["id"] for n in notes} and len(notes) == total - 1
    assert "Larval source management." in next(n["body"] for n in notes if n["id"] == "knw_vector")
    relations = json.loads(files["export/json/relations.json"])
    assert any(r["source"] == "knw_dengue" and r["target"] == "knw_vector" for r in relations)

    rows = list(csv.DictReader(io.StringIO(files["export/csv/notes.csv"].decode("utf-8-sig"))))
    assert {"Dengue", "Vector control"} <= {r["title"] for r in rows} and len(rows) == total - 1

    graph = nx.read_graphml(io.BytesIO(files["export/graph/knowledge.graphml"]))
    assert {"knw_dengue", "knw_vector"} <= set(graph.nodes) and "knw_secret" not in graph.nodes
    assert graph.nodes["knw_dengue"]["label"] == "Dengue"
    assert any(d.get("relation") for _u, _v, d in graph.edges(data=True))

    manifest = json.loads(files["export/manifest.json"])
    assert manifest["max_privacy"] == "academic-confidential" and manifest["counts"]["relations"] >= 1
    assert "left out" in files["export/README.md"].decode()


def test_explicit_restricted_export_and_narrow_public_export(vault_with_classes, tmp_path):
    app = vault_with_classes
    total = app.db.scalar("SELECT COUNT(*) FROM notes")
    everything = export_knowledge(app, tmp_path / "all.zip", max_privacy="restricted")
    assert everything["counts"]["notes"] == total and everything["excluded"]["notes"] == 0
    assert "all/markdown/12 - Attachments/roster-scan.png" in members(tmp_path / "all.zip")

    public = export_knowledge(app, tmp_path / "public.zip", max_privacy="public", formats=("json",))
    files = members(tmp_path / "public.zip")
    assert public["counts"]["notes"] == app.db.scalar("SELECT COUNT(*) FROM notes WHERE privacy = 'public'")
    assert "knw_dengue" in {n["id"] for n in json.loads(files["public/json/notes.json"])}
    assert not [n for n in files if "/markdown/" in n or n.endswith(".graphml")]
    relations = json.loads(files["public/json/relations.json"])
    assert not [r for r in relations if r["target"] == "knw_vector"]  # private note: relation dropped


def test_export_rejects_unknown_options(app, tmp_path):
    with pytest.raises(ValueError, match="privacy"):
        export_knowledge(app, tmp_path / "x.zip", max_privacy="secret")
    with pytest.raises(ValueError, match="format"):
        export_knowledge(app, tmp_path / "x.zip", formats=("pdf",))
    assert not (tmp_path / "x.zip").exists()
