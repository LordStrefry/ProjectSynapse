"""Curation: review decisions written into notes, cautious duplicate detection, lossless merges and the trash."""

import pytest
from fastapi.testclient import TestClient

from synapse_os.knowledge.curation import CurationError
from synapse_os.server import create_app
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.test_server import BASE, CSRF, pair

K = "01 - Knowledge"


def text_of(app, title: str) -> str:
    row = app.notes.find_by_name(title)
    return app.fs.read_text(row["path"])


def nid(app, title: str) -> str:
    return app.notes.find_by_name(title)["id"]


def audit_actions(app) -> list[str]:
    return [r["action"] for r in app.db.query("SELECT action FROM audit_log ORDER BY id")]


# ------------------------------------------------------------------------------------------ review decisions
def test_review_decisions_are_written_into_the_notes(app):
    write_note(app, f"{K}/Wolbachia.md", "---\ntitle: Wolbachia\ntype: concept\n---\n# Wolbachia\n\nAn endosymbiont.\n\n"
               "## Claims\n\n- Wolbachia blocks dengue replication in mosquitoes. [status:: ai-generated] "
               "[confidence:: 0.4] ^c-block\n- Wolbachia occurs in most insects. [status:: ai-generated] ^c-most\n\n"
               "## Relationships\n\n- inhibits:: [[Dengue virus]] [status:: proposed] [by:: ai]\n"
               "- prevents:: [[Dengue]] [status:: proposed] [by:: ai]\n- causes:: [[Zika]] [status:: proposed]\n")
    write_note(app, f"{K}/Dengue virus.md", "---\ntype: concept\n---\n# Dengue virus\n")
    write_note(app, f"{K}/Dengue.md", "---\ntype: concept\n---\n# Dengue\n")
    app.indexer.full_scan()
    w = nid(app, "Wolbachia")

    def item(kind, title, **data):
        key = f"{kind}:{title}"
        return app.review.get(app.review.add(kind, title, "", dedupe_key=key, data={"note_id": w, "note_title":
                                                                                     "Wolbachia", **data}))

    accept = item("proposed-relation", "inhibits", relation="inhibits", target="Dengue virus")
    out = app.curation.apply_review(accept, "accept", actor="dev_1")
    assert out["item"]["status"] == "resolved" and out["result"]["status"] == "accepted"
    assert "- inhibits:: [[Dengue virus]] [status:: accepted] [by:: ai] [reviewed::" in text_of(app, "Wolbachia")
    link = app.db.one("SELECT status FROM links WHERE src_id = ? AND rel = 'inhibits'", (w,))
    assert link["status"] == "accepted"
    with pytest.raises(CurationError, match="already resolved"):
        app.curation.apply_review(app.review.get(accept["id"]), "accept")

    reject = item("proposed-relation", "prevents", relation="prevents", target="Dengue")
    app.curation.apply_review(reject, "reject", note="Only reduces transmission; not shown to prevent disease.")
    assert "- prevents:: [[Dengue]] [status:: rejected]" in text_of(app, "Wolbachia")
    assert "Only reduces transmission" in text_of(app, "Reflection Log")
    edges = {e["rel"]: e for e in app.graph.graph().edges if e["source"] == w}
    assert "prevents" not in edges, "a rejected relationship is not drawn"
    assert edges["inhibits"]["status"] == "accepted" and edges["inhibits"]["strength"] == 1.0

    # Edited away in Obsidian before the decision: nothing to change, the item is closed and says why.
    gone = item("proposed-relation", "causes", relation="causes", target="Zika")
    path = app.notes.get_row(w)["path"]
    write_note(app, path, app.fs.read_text(path).replace("- causes:: [[Zika]] [status:: proposed]\n", ""))
    app.indexer.full_scan()
    assert app.curation.apply_review(gone, "accept")["result"] == {"gone": True}
    assert app.review.get(gone["id"])["resolution"] == "the relationship is no longer in the note"

    verified = item("low-confidence-claim", "block", block_id="c-block")
    app.curation.apply_review(verified, "accept")
    assert "replication in mosquitoes. [status:: user-verified]" in text_of(app, "Wolbachia")
    disputed = item("low-confidence-claim", "most", block_id="c-most")
    app.curation.apply_review(disputed, "reject", note="Estimates range from 40 to 66 percent of species.")
    assert "occurs in most insects. [status:: disputed]" in text_of(app, "Wolbachia")

    dup = item("possible-duplicate", "dup", a=w, b=nid(app, "Dengue"))
    with pytest.raises(CurationError, match="Merge"):
        app.curation.apply_review(dup, "accept")
    assert app.curation.apply_review(dup, "reject")["result"] == {"kept_both": True}
    conflict = item("sync-conflict", "copy")
    with pytest.raises(CurationError, match="does not apply"):
        app.curation.apply_review(conflict, "accept")
    assert app.curation.apply_review(conflict, "done")["item"]["status"] == "resolved"
    assert {"review-accept", "review-reject", "review-done"} <= set(audit_actions(app))


# ------------------------------------------------------------------------------------------ duplicates
def test_duplicate_detection_is_cautious(app):
    def concept(title, *, type_="concept", extra="", body=""):
        write_note(app, f"{K}/{title}.md", f"---\ntitle: {title}\ntype: {type_}\n{extra}---\n# {title}\n\n{body}\n")

    concept("Antibody-dependent enhancement (ADE)")
    concept("ADE")
    concept("Dengue virus")
    concept("Dengue viruses")
    concept("Hepatitis A")
    concept("Hepatitis B")
    concept("Mercury (planet)")
    concept("Venus (planet)")
    concept("Type 1 diabetes")
    concept("Type 2 diabetes")
    concept("Dengue")
    concept("Severe dengue")
    concept("World Health Organization", type_="entity")
    concept("WHO", type_="entity")
    concept("Influenza virus", body="\n## Relationships\n\n- subtype_of:: [[Influenza viruses]]\n")
    concept("Influenza viruses")
    concept("Measles", extra="aliases: [Rubeola]\n")
    concept("Rubeola")
    app.indexer.full_scan()

    pairs = app.curation.find_duplicates(flag=False)
    found = {frozenset((p["a"]["title"], p["b"]["title"])): p for p in pairs}
    assert set(found) == {frozenset(x) for x in [
        ("Antibody-dependent enhancement (ADE)", "ADE"), ("Dengue virus", "Dengue viruses"),
        ("World Health Organization", "WHO"), ("Measles", "Rubeola")]}, sorted(map(sorted, found))
    assert any("both are called" in r for r in found[frozenset(("Measles", "Rubeola"))]["reasons"])
    assert any("abbreviate" in r for r in found[frozenset(("World Health Organization", "WHO"))]["reasons"])
    assert not app.review.list(kind="possible-duplicate"), "flag=False only reports"

    flagged = app.curation.find_duplicates(flag=True)
    assert len(app.review.list(kind="possible-duplicate")) == len(flagged) == 4
    # Saying "they are different" is remembered: the pair is not proposed again.
    measles = next(i for i in app.review.list(kind="possible-duplicate") if "Measles" in i["title"])
    app.curation.apply_review(measles, "reject")
    app.curation.find_duplicates(flag=True)
    assert len(app.review.list(kind="possible-duplicate")) == 3
    assert app.review.get(measles["id"])["status"] == "resolved"


# ------------------------------------------------------------------------------------------ merge
def seed_merge(app):
    write_note(app, f"{K}/Antibody-dependent enhancement.md", (
        "---\ntitle: Antibody-dependent enhancement\ntype: concept\ndomain: immunology\nprivacy: personal\n"
        "created: 2026-03-01T00:00:00Z\n---\n# Antibody-dependent enhancement\n\n"
        "Non-neutralizing antibodies can increase infection. See also [[ADE]].\n\n"
        "## Claims\n\n- ADE is described for dengue.[^1] [status:: source-supported] ^c-1\n\n"
        "## Relationships\n\n- related_to:: [[Dengue]]\n- same_as:: [[ADE]]\n\n"
        "## Sources\n\n[^1]: Halstead SB, 1977.\n"))
    write_note(app, f"{K}/ADE.md", (
        "---\ntitle: ADE\ntype: concept\naliases: [antibody enhancement]\ntags: [immunology/antibodies]\n"
        "domain: virology\nprivacy: private\ndoi: 10.1000/example\ncreated: 2026-01-15T00:00:00Z\n---\n# ADE\n\n"
        "> [!abstract] Summary\n> Enhanced infection mediated by antibodies.\n\n"
        "Sub-neutralizing antibody levels matter. Compare [[Antibody-dependent enhancement]].\n\n"
        "## Mechanism\n\nFc-gamma receptor uptake.[^1]\n\n### Notes\n\nMy own thoughts.\n\n"
        "## Claims\n\n- Secondary infection with a different serotype raises severe dengue risk.[^1] "
        "[status:: ai-generated] [confidence:: 0.5] ^c-1\n"
        "- ADE is described for dengue. [status:: unverified] ^c-2\n\n"
        "## Relationships\n\n- causes:: [[Severe dengue]] [status:: proposed] [by:: ai]\n"
        "- same_as:: [[Antibody-dependent enhancement]]\n\n"
        "## Open Questions\n\n- [x] Does ADE occur with Zika? ^q-zika\n\n"
        "## Sources\n\n[^1]: Katzelnick LC et al., 2017.\n\n"
        "## History\n\n- 2026-01-15 10:00 UTC — Created by hand\n"))
    write_note(app, f"{K}/Severe dengue.md", "---\ntype: concept\n---\n# Severe dengue\n")
    write_note(app, f"{K}/Dengue.md", "---\ntype: concept\n---\n# Dengue\n")
    app.indexer.full_scan()
    ade = nid(app, "ADE")
    write_note(app, f"{K}/Vaccines.md", (
        f"---\ntitle: Vaccines\ntype: concept\nrelated: ['[[ADE]]']\nbasis: {ade}\n---\n# Vaccines\n\n"
        "Dengvaxia raised concerns about [[ADE]] (see [[ADE#^c-1|the serotype claim]]).\n\n![[ADE]]\n\n"
        f"## Claims\n\n- Seronegative recipients had more severe dengue. [sources:: {ade}] ^c-v\n\n"
        "## Relationships\n\n- example_of:: [[ADE]]\n"))
    app.indexer.full_scan()


def test_merge_keeps_everything_and_relinks(app):
    seed_merge(app)
    keep, other = nid(app, "Antibody-dependent enhancement"), nid(app, "ADE")
    plan = app.curation.merge_plan(keep, other)
    assert plan["moves"] == {"claims": 2, "relationships": 2, "questions": 1, "footnotes": 1,
                             "sections": ["Mechanism", "Notes"], "words_of_text": 21}
    assert plan["new_aliases"] == ["ADE", "antibody enhancement"]
    assert plan["rewrites"] == {"notes": 1, "examples": ["Vaccines"]}
    assert plan["privacy"] == {"result": "private", "changes": True}
    assert app.fs.exists(f"{K}/ADE.md"), "a plan changes nothing"
    with pytest.raises(CurationError):
        app.curation.merge_plan(keep, keep)

    report = app.curation.merge(keep, other, actor="dev_1")
    assert report["claims_added"] == 1 and report["claims_already_there"] == 1
    assert report["relationships"] == 1 and report["questions"] == 1 and report["footnotes"] == 1
    assert sorted(report["self_relations_removed"]) == ["same_as → ADE", "same_as → Antibody-dependent enhancement"]
    assert report["notes_relinked"] == 1 and not app.fs.exists(f"{K}/ADE.md")

    merged = text_of(app, "Antibody-dependent enhancement")
    doc = parse_note(merged)
    fm = doc.frontmatter
    assert fm["aliases"] == ["ADE", "antibody enhancement"] and fm["tags"] == ["immunology/antibodies"]
    assert fm["domain"] == "immunology" and fm["domains"] == ["virology"] and fm["privacy"] == "private"
    assert fm["doi"] == "10.1000/example" and fm["merged_from"] == [other]
    assert str(fm["created"]).startswith("2026-01-15")
    # The kept note's own link to the merged one is now plain text; nothing points at itself.
    assert "See also ADE." in merged and "[[ADE]]" not in merged
    # Footnote 1 of the merged note had different text: renamed, and its references follow.
    assert doc.footnotes == {"1": "Halstead SB, 1977.", "1-2": "Katzelnick LC et al., 2017."}
    assert "## From “ADE”" in merged and "### Mechanism\n\nFc-gamma receptor uptake.[^1-2]" in merged
    assert "#### Notes\n\nMy own thoughts." in merged  # level 4: no longer a SYNAPSE section
    assert "## From “ADE”\n\n> [!abstract] Summary" in merged
    assert "> [!abstract] Summary\n> Enhanced infection mediated by antibodies." in merged
    assert "Compare Antibody-dependent enhancement." in merged  # a link to the kept note became text
    claims = {c.text: c for c in doc.claims}
    serotype = claims["Secondary infection with a different serotype raises severe dengue risk."]
    assert serotype.block_id != "c-1" and serotype.source_refs == ["1-2"]
    assert serotype.attrs["status"] == "ai-generated" and serotype.attrs["confidence"] == "0.5"
    assert claims["ADE is described for dengue."].attrs["status"] == "source-supported"
    assert {(r.rel, r.target) for r in doc.relations} == {("related_to", "Dengue"), ("causes", "Severe dengue")}
    assert [(q.text, q.answered) for q in doc.questions] == [("Does ADE occur with Zika?", True)]
    assert "Created by hand (in “ADE”)" in merged and "Merged “ADE” into this note (dev_1)" in merged

    vaccines = text_of(app, "Vaccines")
    assert "concerns about [[Antibody-dependent enhancement|ADE]]" in vaccines
    assert f"[[Antibody-dependent enhancement#^{serotype.block_id}|the serotype claim]]" in vaccines
    assert "![[Antibody-dependent enhancement]]" in vaccines
    assert "- example_of:: [[Antibody-dependent enhancement|ADE]]" in vaccines
    assert f"[sources:: {keep}]" in vaccines and other not in vaccines
    vfm = parse_note(vaccines).frontmatter
    assert vfm["related"] == ["[[Antibody-dependent enhancement|ADE]]"] and vfm["basis"] == keep

    v = nid(app, "Vaccines")
    assert {r["dst_id"] for r in app.db.query("SELECT dst_id FROM links WHERE src_id = ?", (v,))} == {keep}
    assert app.db.one("SELECT 1 FROM notes WHERE id = ?", (other,)) is None
    assert app.notes.find_by_name("ADE")["id"] == keep, "the old name now finds the kept note"
    assert "notes-merged" in audit_actions(app)
    assert "Merged the duplicate note “ADE”" in text_of(app, "Reflection Log")

    # The merged note can be put back from the trash.
    entry = next(i for i in app.fs.list_trash() if i["path"] == f"{K}/ADE.md")
    assert entry["id"] == report["trash"]
    restored = app.fs.restore_from_trash(entry["id"])
    assert restored == f"{K}/ADE.md" and app.fs.read_text(restored).startswith("---\ntitle: ADE\n")
    assert not any(i["id"] == entry["id"] for i in app.fs.list_trash())


def test_trash_restore_never_overwrites(app):
    write_note(app, f"{K}/Note.md", "# Note\n\nfirst\n")
    app.indexer.full_scan()
    app.fs.delete_to_trash(f"{K}/Note.md")
    write_note(app, f"{K}/Note.md", "# Note\n\nsecond\n")
    entry = app.fs.list_trash()[0]
    restored = app.fs.restore_from_trash(entry["id"])
    assert restored == f"{K}/Note (restored).md" and "first" in app.fs.read_text(restored)
    assert "second" in app.fs.read_text(f"{K}/Note.md")
    for bad in ("../../etc/passwd", "20260101T000000Z/../../x.md", "nonsense", ""):
        with pytest.raises((ValueError, FileNotFoundError)):
            app.fs.restore_from_trash(bad)


# ------------------------------------------------------------------------------------------ API
@pytest.fixture()
def api(app, tmp_path):
    with TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE) as client:
        yield client


def test_curation_over_the_api(app, api):
    seed_merge(app)
    reader = {**pair(api, scopes=["read"], name="Phone"), **CSRF}
    writer = {**pair(api, scopes=["read", "write"], name="Laptop"), **CSRF}
    keep, other = nid(app, "Antibody-dependent enhancement"), nid(app, "ADE")

    pairs = api.get("/api/duplicates", headers=reader).json()["pairs"]
    assert any({p["a"]["id"], p["b"]["id"]} == {keep, other} for p in pairs)
    assert api.post("/api/duplicates/scan", headers=reader).status_code == 403
    assert api.post("/api/duplicates/scan", headers=writer).json()["new_review_items"] >= 1
    queue = api.get("/api/review", params={"kind": "possible-duplicate"}, headers=reader).json()["items"]
    assert queue and queue[0]["actions"].keys() == {"reject", "done", "dismiss"}
    r = api.post(f"/api/review/{queue[0]['id']}", json={"action": "accept"}, headers=writer)
    assert r.status_code == 400 and "Merge" in r.json()["error"]

    body = {"keep": keep, "merge": other}
    assert api.post("/api/notes/merge", json=body, headers=reader).status_code == 403
    first = api.post("/api/notes/merge", json=body, headers=writer)
    assert first.status_code == 409 and first.json()["plan"]["merge"]["title"] == "ADE"
    wrong = api.post("/api/notes/merge", json={"keep": other, "merge": keep,
                                              "confirm_token": first.json()["confirm_token"]}, headers=writer)
    assert wrong.status_code == 409, "a token confirms only the merge it was issued for"
    token = api.post("/api/notes/merge", json=body, headers=writer).json()["confirm_token"]
    done = api.post("/api/notes/merge", json={**body, "confirm_token": token}, headers=writer)
    assert done.status_code == 200 and done.json()["notes_relinked"] == 1
    assert app.review.get(queue[0]["id"])["status"] == "resolved"
    assert api.post("/api/notes/merge", json={"keep": keep, "merge": "knw_gone"}, headers=writer).status_code == 404

    trash = api.get("/api/trash", headers=reader).json()
    entry = next(i for i in trash["items"] if i["path"].endswith("ADE.md"))
    assert api.post("/api/trash/restore", json={"id": entry["id"]}, headers=reader).status_code == 403
    assert api.post("/api/trash/restore", json={"id": "20260101T000000Z/../x.md"}, headers=writer).status_code == 404
    back = api.post("/api/trash/restore", json={"id": entry["id"]}, headers=writer).json()
    assert back["note_id"] == other and app.fs.exists(back["path"])
    assert "trash-restored" in audit_actions(app)
