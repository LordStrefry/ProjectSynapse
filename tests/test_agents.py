"""Specialised agents: each one looks things up with its own toolkit before answering, and that briefing still
helps when no language model is available."""

import pytest

from synapse_os.agents.briefings import briefing
from tests.conftest import write_note
from tests.test_assistant import no_rate_limit_waits, ollama, research  # noqa: F401

QUESTION = "How does antibody-dependent enhancement relate to severe dengue?"


def seed(app):
    k = "01 - Knowledge"
    write_note(app, f"{k}/Antibody-dependent enhancement.md",
               "---\ntype: concept\naliases: [ADE]\n---\n# Antibody-dependent enhancement\n\n"
               "Antibody-dependent enhancement increases dengue virus uptake and severe dengue risk. "
               "See [[Halstead 1977]].\n\n## Claims\n\n"
               "- Antibody-dependent enhancement explains most severe dengue. [status:: disputed] ^c-most\n"
               "- Antibody-dependent enhancement requires sub-neutralizing antibody titers. [status:: verified] "
               "[sources:: src] ^c-titers\n\n"
               "## Relationships\n\n- causes:: [[Severe dengue]] [status:: proposed] [by:: ai]\n"
               "- contradicts:: [[Original antigenic sin]] [status:: accepted]\n")
    write_note(app, f"{k}/Severe dengue.md",
               "---\ntype: concept\n---\n# Severe dengue\n\nSevere dengue with plasma leakage; antibody-dependent "
               "enhancement is discussed as a cause.\n\n## Relationships\n\n- prerequisite_for:: [[Dengue vaccines]]\n")
    write_note(app, f"{k}/Original antigenic sin.md", "---\ntype: concept\n---\n# Original antigenic sin\n\nImprinting.\n")
    write_note(app, f"{k}/Dengue vaccines.md", "---\ntype: concept\n---\n# Dengue vaccines\n\nVaccines against dengue.\n")
    write_note(app, f"{k}/Antibody enhancement (ADE).md",
               "---\ntype: concept\n---\n# Antibody enhancement (ADE)\n\nA second note about antibody-dependent "
               "enhancement in severe dengue.\n")
    write_note(app, "03 - Sources/Halstead 1977.md",
               "---\ntype: source\ntitle: Halstead 1977\nretracted: true\ndoi: 10.5555/test.halstead\n"
               "study_design: animal-study\nevidence_level: animal\n---\n# Halstead 1977\n\nMonkeys and dengue.\n")
    write_note(app, "07 - Personal/Ward notes.md",
               "---\ntype: note\nprivacy: private\n---\n# Ward notes\n\nAntibody-dependent enhancement in severe dengue "
               "cases on the ward.\n\n## Claims\n\n- Ward claim zebra-417 about severe dengue. [status:: ai-generated]\n")
    write_note(app, f"{k}/Dengue PCR protocol.md",
               "---\ntype: procedure\n---\n# Dengue PCR protocol\n\n> [!abstract] Summary\n> RT-PCR steps for dengue "
               "serotyping.\n\n## Steps\n\n1. Extract RNA.\n")
    app.refresh_index()


def ids(app, *titles):
    return [app.notes.find_by_name(t)["id"] for t in titles]


def everything(_privacy):
    return True


def shareable(privacy):
    return privacy in ("public", "personal")


def test_each_agent_brings_its_own_findings(app):
    seed(app)
    notes = ids(app, "Antibody-dependent enhancement", "Severe dengue", "Ward notes")

    critic = briefing(app, "critic", question=QUESTION, note_ids=notes, project_id=None, visible=everything)
    assert "Claims in these notes by status:" in critic
    assert "- [disputed] Antibody-dependent enhancement explains most severe dengue." in critic
    assert "Recorded contradiction: “Antibody-dependent enhancement” contradicts “Original antigenic sin”" in critic
    assert "RETRACTED sources linked from these notes: Halstead 1977." in critic
    # What an external provider may not see never reaches its briefing.
    assert "zebra-417" in critic
    assert "zebra-417" not in briefing(app, "critic", question=QUESTION, note_ids=notes, project_id=None,
                                       visible=shareable)

    carto = briefing(app, "cartographer", question=QUESTION, note_ids=notes, project_id=None, visible=everything)
    assert "- Antibody-dependent enhancement —causes→ Severe dengue [proposed; causal]" in carto
    assert "proposals, not facts" in carto

    mentor = briefing(app, "mentor", question=QUESTION, note_ids=ids(app, "Dengue vaccines"), project_id=None,
                      visible=everything)
    assert "reading never counts" in mentor
    assert "Recorded prerequisites for “Dengue vaccines”, in order: Severe dengue." in mentor

    app.curation.find_duplicates(flag=True)
    archivist = briefing(app, "archivist", question=QUESTION, note_ids=notes, project_id=None, visible=everything)
    assert "Possible duplicates awaiting review: " in archivist
    assert "Antibody enhancement (ADE)" in archivist

    pid = app.projects.create("Dengue review")["id"]
    app.projects.add_task(pid, "Draft the introduction", due="2020-01-01")
    strategist = briefing(app, "strategist", question="What should I do next?", note_ids=[], project_id=pid,
                          visible=everything)
    assert "Current project:\nProject “Dengue review”" in strategist
    assert "- 2020-01-01: Draft the introduction (Dengue review) — OVERDUE" in strategist

    forge = briefing(app, "forge", question="dengue PCR serotyping protocol", note_ids=[], project_id=None,
                     visible=everything)
    assert forge.startswith("Procedures already written down in the vault:")
    assert "Dengue PCR protocol" in forge
    assert briefing(app, "core", question=QUESTION, note_ids=notes, project_id=None, visible=everything) is None


def test_agent_briefing_is_the_answer_when_no_model_is_available(app):
    seed(app)
    res = app.assistant.ask(QUESTION, agent="critic", research=False)
    assert res["provider"]["provider"] == "extractive"
    assert res["answer"].startswith("**CRITIC briefing** (looked up by SYNAPSE in your vault; no AI involved):")
    assert "Claims in these notes by status:" in res["briefing"]


@pytest.mark.usefixtures("research")
def test_agent_briefing_reaches_the_model(app, request):
    server = request.getfixturevalue("ollama")
    seed(app)
    res = app.assistant.ask(QUESTION, agent="cartographer", research=False)
    assert res["provider"]["provider"] == "ollama"
    prompts = [body["messages"][-1]["content"] for path, body in server.requests
               if path == "/api/chat" and not body.get("format")]
    assert any("CARTOGRAPHER BRIEFING (looked up by SYNAPSE in the user's vault" in p for p in prompts)
    assert any("—causes→ Severe dengue [proposed; causal]" in p for p in prompts)
