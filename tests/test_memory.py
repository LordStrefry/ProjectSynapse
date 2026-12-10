"""Memory: personal memory with approval, corrections that keep history, forgetting with cascades."""

from pathlib import Path

import httpx
import pytest

from synapse_os.knowledge.memory import MemoryError_, detect_memory_request
from synapse_os.research import ResearchEngine
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.research_fixtures import Router

DENGUE = """---
id: knw_dengue
type: concept
title: Dengue
privacy: personal
---
# Dengue

Dengue is a mosquito-borne viral infection.

## Claims
- Dengue is caused by three serotypes.[^src_who] status:: ai-generated ^c-old
- Aedes aegypti is the main vector.[^src_who][^src_cdc] status:: source-supported ^c-vector
- Severe dengue involves plasma leakage.[^src_cdc] status:: ai-generated ^c-severe

[^src_who]: WHO fact sheet
[^src_cdc]: CDC clinical guidance
"""

LINKER = """---
id: knw_vectors
type: concept
title: Mosquito vectors
---
# Mosquito vectors

Vectors of [[Dengue]] and other arboviruses.
"""


@pytest.fixture()
def dengue(app):
    write_note(app, "01 - Knowledge/Dengue.md", DENGUE)
    write_note(app, "01 - Knowledge/Mosquito vectors.md", LINKER)
    app.refresh_index()
    return app.notes.get_row("knw_dengue")


def read(app, rel):
    return (Path(app.config.vault.path) / rel).read_text(encoding="utf-8")


def test_detect_memory_request():
    assert detect_memory_request("Remember that I prefer graduate-level explanations.") == {
        "text": "I prefer graduate-level explanations", "section": "Learning preferences", "personal": True}
    assert detect_memory_request("please remember: my thesis is on dengue vector control")["section"] == "Ongoing projects"
    assert detect_memory_request("Keep in mind that I want to work in infection prevention")["section"] == "Goals"
    assert detect_memory_request("Note that the lab meeting moved to Thursdays.")["section"] == "Notes to self"
    for not_a_request in ("Remember when we discussed dengue?", "Remember what we established about ADE",
                          "What is ADE?", "remember", "Explain why I should remember serotypes"):
        assert detect_memory_request(not_a_request) is None, not_a_request


def test_remember_and_forget_personal_memory(app):
    m = app.memory.remember("I prefer graduate-level explanations", section="Learning preferences")
    assert m["created"] and m["id"].startswith("per_profile:m-")
    profile = app.notes.get_row("per_profile")
    text = read(app, profile["path"])
    section = text.split("## Learning preferences", 1)[1].split("\n## ", 1)[0]
    assert "- I prefer graduate-level explanations ^m-" in section

    again = app.memory.remember("I prefer graduate-level explanations.")
    assert not again["created"] and again["id"] == m["id"], "remembering twice does not duplicate"

    listed = app.memory.list(kind="personal")
    assert [r["id"] for r in listed] == [m["id"]]
    assert listed[0]["privacy"] == "private"
    assert any(r["id"] == m["id"] for r in app.memory.list(query="graduate-level explanations"))

    report = app.memory.forget(m["id"])
    assert report.kind == "personal-memory"
    assert "graduate-level" not in read(app, profile["path"])
    assert app.memory.list(kind="personal") == []
    actions = [r["action"] for r in app.db.query("SELECT action, detail FROM audit_log ORDER BY id")]
    assert "remember" in actions and "forget-memory" in actions
    assert app.db.scalar("SELECT COUNT(*) FROM audit_log WHERE detail LIKE '%graduate-level%'") == 0
    assert any("version history" in n for n in report.notes), "says where copies remain"
    assert any("graduate-level" in app.fs.read_version(profile["path"], v["version"])
               for v in app.fs.history(profile["path"]))

    m2 = app.memory.remember("I enjoy Magic: The Gathering deck building")
    app.memory.forget(m2["id"], permanent=True)
    assert app.fs.history(profile["path"]) == [], "permanent forgetting purges the note's version history"


def test_remember_refuses_sensitive_identifiers(app):
    with pytest.raises(MemoryError_):
        app.memory.remember("My SSN is 123-45-6789")
    assert app.memory.list(kind="personal") == []


def test_question_pipeline_proposes_memory_without_saving(app):
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(router := Router()))
    profile = app.notes.get_row("per_profile")
    before = read(app, profile["path"])
    res = app.assistant.ask("Remember that I am preparing for the CPH exam.")
    assert res["memory_suggestions"] == [{"text": "I am preparing for the CPH exam", "section": "Ongoing projects",
                                          "personal": True, "note": profile["path"]}]
    assert "Nothing has been saved yet" in res["answer"]
    assert res["provider"]["provider"] == "synapse" and not res["research"]["performed"]
    assert router.calls == [] and read(app, profile["path"]) == before
    assert res["knowledge"]["conversation_note"] is None
    # Approval is a separate, explicit action:
    s = res["memory_suggestions"][0]
    app.memory.remember(s["text"], section=s["section"])
    assert "- I am preparing for the CPH exam ^m-" in read(app, profile["path"])


def test_correction_keeps_the_old_claim_and_logs_why(app, dengue):
    out = app.memory.correct_claim("knw_dengue#c-old", "Dengue is caused by four serotypes (DENV-1 to DENV-4).",
                                   reason="Checked the WHO fact sheet", uncertainty="A fifth serotype was proposed in 2013",
                                   sources=["src_who"])
    new_block = out["new_claim"].split("#")[1]
    doc = parse_note(read(app, dengue["path"]))
    claims = {c.block_id: c for c in doc.claims}
    assert claims["c-old"].attrs["status"] == "outdated" and claims["c-old"].attrs["superseded_by"] == new_block
    assert claims[new_block].attrs["status"] == "user-asserted" and claims[new_block].attrs["supersedes"] == "c-old"
    assert "three serotypes" in claims["c-old"].text, "the previous conclusion is preserved, not erased"

    log_text = read(app, app.notes.get_row("sys_reflection_log")["path"])
    assert "**correction**" in log_text and "three serotypes" in log_text and "four serotypes" in log_text
    assert "Why: Checked the WHO fact sheet" in log_text and "fifth serotype" in log_text
    assert app.memory.list(kind="reflective")
    statuses = {r["id"]: r["status"] for r in app.db.query("SELECT id, status FROM claims WHERE note_id = 'knw_dengue'")}
    assert statuses["knw_dengue#c-old"] == "outdated" and statuses[out["new_claim"]] == "user-asserted"
    with pytest.raises(ValueError):
        app.memory.correct_claim(out["new_claim"], "Dengue is caused by four serotypes (DENV-1 to DENV-4)", reason="same")


def test_dispute_is_recorded_in_reflective_memory(app, dengue):
    app.memory.set_claim_status("knw_dengue#c-severe", "disputed", reason="Seen a conflicting review")
    assert app.db.scalar("SELECT status FROM claims WHERE id = 'knw_dengue#c-severe'") == "disputed"
    assert "**dispute**" in read(app, app.notes.get_row("sys_reflection_log")["path"])
    with pytest.raises(ValueError):
        app.memory.set_claim_status("knw_dengue#c-severe", "definitely-true")


def test_forgetting_a_claim_removes_orphaned_footnotes(app, dengue):
    report = app.memory.forget("knw_dengue#c-severe")
    assert report.kind == "claim"
    text = read(app, dengue["path"])
    assert "plasma leakage" not in text
    assert "[^src_cdc]: CDC clinical guidance" in text, "still cited by another claim"
    app.memory.forget("knw_dengue#c-vector")
    text = read(app, dengue["path"])
    assert "[^src_cdc]:" not in text and "[^src_who]: WHO fact sheet" in text
    assert app.db.scalar("SELECT COUNT(*) FROM claims WHERE note_id = 'knw_dengue'") == 1
    with pytest.raises(LookupError):
        app.memory.forget("knw_dengue#c-vector")


def test_forgetting_a_note_cascades_and_explains_retention(app, dengue):
    app.search.ensure_embeddings()  # cache vectors for the note's chunks
    hashes = [r["hash"] for r in app.db.query("SELECT hash FROM chunks WHERE note_id = 'knw_dengue'")]
    assert hashes and app.db.scalar(
        f"SELECT COUNT(*) FROM embedding_cache WHERE text_hash IN ({','.join('?' * len(hashes))})", hashes)
    report = app.memory.forget("knw_dengue")
    for table in ("notes", "chunks", "claims", "memories"):
        column = "id" if table == "notes" else "note_id"
        assert app.db.scalar(f"SELECT COUNT(*) FROM {table} WHERE {column} = 'knw_dengue'") == 0, table
    assert app.db.scalar(
        f"SELECT COUNT(*) FROM embedding_cache WHERE text_hash IN ({','.join('?' * len(hashes))})", hashes) == 0
    assert not (Path(app.config.vault.path) / dengue["path"]).exists()
    assert any(app.paths.trash_dir.rglob("Dengue.md")), "recoverable from trash"
    assert any("Mosquito vectors" in n for n in report.notes), "inbound links are reported, not silently edited"
    assert any("trash" in n for n in report.notes)
    assert "[[Dengue]]" in read(app, "01 - Knowledge/Mosquito vectors.md")
    assert app.search.search("serotypes")["results"] == [] or all(
        r["id"] != "knw_dengue" for r in app.search.search("serotypes")["results"])


def test_permanent_forget_purges_history_and_trash(app, dengue):
    app.notes.patch("knw_dengue", lambda doc: doc.append_to_titled_section("Notes", ["- an edit"]))
    assert app.fs.history(dengue["path"]), "an earlier version exists"
    report = app.memory.forget("knw_dengue", permanent=True)
    assert any("version history" in r for r in report.removed)
    assert app.fs.history(dengue["path"]) == []
    assert not any(app.paths.trash_dir.rglob("Dengue.md"))


def test_forgetting_a_conversation_removes_its_records(app):
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(Router()))
    res = app.assistant.ask("What is antibody-dependent enhancement in dengue?", research=False)
    note = res["knowledge"]["conversation_note"]
    assert note is not None
    cid = res["conversation"]["id"]
    app.memory.forget(note["id"])
    assert app.db.scalar("SELECT COUNT(*) FROM conversations WHERE id = ?", (cid,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)) == 0


def test_system_notes_and_summaries_cannot_be_forgotten_by_accident(app, dengue):
    with pytest.raises(MemoryError_):
        app.memory.forget("sys_reflection_log")
    with pytest.raises(MemoryError_):
        app.memory.forget("knw_dengue:summary")
    with pytest.raises(LookupError):
        app.memory.forget("knw_nothing:L1")


def test_reflection_and_timeline(app):
    app.memory.reflect("Lesson: check serotype counts against WHO before trusting AI summaries.")
    rows = app.memory.list(kind="reflective")
    assert any("serotype counts" in r["text"] for r in rows)
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(Router()))
    app.assistant.ask("What is antibody-dependent enhancement in dengue?", research=False)
    timeline = app.memory.timeline(days=1)
    assert timeline and timeline[0]["type"] == "conversation"
    assert app.memory.stats().get("episodic", 0) >= 1
