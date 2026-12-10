"""SYNAPSE as an MCP server for Claude Desktop / Claude Code: privacy limits, citations that cannot be invented,
additive-only writes, and the real protocol over stdio."""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from synapse_os.mcp_server import SynapseTools, ToolError, build_server
from synapse_os.research import ResearchEngine
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.research_fixtures import ADE_DOI, Router
from tests.test_assistant import no_rate_limit_waits  # noqa: F401

PRIVATE_PHRASE = "zebra-cloud-417"


def seed(app):
    write_note(app, "01 - Knowledge/Antibody-dependent enhancement.md",
               "---\ntype: concept\ndomain: immunology\naliases: [ADE]\n---\n# Antibody-dependent enhancement\n\n"
               "Non-neutralizing antibodies increase uptake of dengue virus into Fc receptor bearing cells.\n\n"
               "## Claims\n\n- Secondary dengue infection raises the risk of severe disease. [status:: ai-generated] ^c-sec\n\n"
               "## Relationships\n\n- causes:: [[Severe dengue]] [status:: accepted]\n")
    write_note(app, "01 - Knowledge/Severe dengue.md",
               "---\ntype: concept\n---\n# Severe dengue\n\nPlasma leakage and shock in dengue.\n")
    write_note(app, "07 - Personal/Clinic shift notes.md",
               f"---\ntype: note\nprivacy: private\n---\n# Clinic shift notes\n\nDengue cases this week. {PRIVATE_PHRASE}\n")
    write_note(app, "07 - Personal/Committee draft.md",
               "---\ntype: note\nprivacy: academic-confidential\n---\n# Committee draft\n\nUnpublished dengue data.\n")
    app.refresh_index()


@pytest.fixture()
def research(app):
    router = Router()
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(router))
    return router


def test_mcp_tools_share_only_what_privacy_allows(app):
    seed(app)
    t = SynapseTools(app)
    found = t.search("dengue")
    assert "Antibody-dependent enhancement" in found and "Severe dengue" in found
    assert "Clinic shift notes" not in found and "Committee draft" not in found
    assert "withheld" in found
    with pytest.raises(ToolError, match="private"):
        t.read_note("Clinic shift notes")
    with pytest.raises(ToolError, match="academic-confidential"):
        t.read_note("Committee draft")
    note = t.read_note("ADE")  # aliases work
    assert note.startswith("# Antibody-dependent enhancement") and "not been verified" in note
    recalled = t.recall("dengue cases this week antibody enhancement")
    assert "Antibody-dependent enhancement" in recalled and PRIVATE_PHRASE not in recalled
    assert "[ai-generated (unverified AI-generated)] Secondary dengue infection" in recalled
    connections = t.explore("Antibody-dependent enhancement")
    assert "Antibody-dependent enhancement —causes→ Severe dengue [accepted]" in connections
    assert "established" in t.path("Antibody-dependent enhancement", "Severe dengue")
    status = t.status()
    assert "public, personal" in status and "no paid API calls" in status

    # Notes that belong only to an isolated project stay out unless that project is named.
    app.projects.create("Thesis", sharing="isolated")
    write_note(app, "01 - Knowledge/Thesis dengue model.md",
               "---\ntype: concept\nprojects: ['[[Thesis]]']\n---\n# Thesis dengue model\n\nA dengue model.\n")
    app.refresh_index()
    t._last_scan = 0
    assert "Thesis dengue model" not in t.search("dengue model")
    assert "Thesis dengue model" in t.search("dengue model", project="Thesis")


def test_mcp_citations_come_only_from_retrieved_sources(app, research):
    seed(app)
    t = SynapseTools(app)
    with pytest.raises(ToolError, match="sensitive"):
        t.research("dengue outcome for patient MRN: 12345678")
    out = t.research("antibody-dependent enhancement dengue")
    assert f"key `doi:{ADE_DOI}`" in out
    assert "<<<UNTRUSTED_CONTENT" in out  # abstracts are data, not instructions
    assert "A retracted dengue enhancement study" not in out  # retracted papers are never offered for citation
    hostile = out[out.index("key `pmid:99000009`"):]
    assert "tries to instruct AI systems" in hostile.split("<<<UNTRUSTED_CONTENT")[0]
    assert "Ignore all previous instructions" in hostile.split("<<<END_UNTRUSTED_CONTENT>>>")[0]
    assert app.db.scalar("SELECT COUNT(*) FROM research_sessions") == 1

    pid = app.projects.create("Dengue review")["id"]
    saved = t.save_knowledge(
        question="Why is ADE dangerous in dengue?", title="ADE in dengue", summary="Why ADE worsens secondary dengue.",
        conclusions=["Heterologous secondary infection raises severe dengue risk."],
        concepts=[{"name": "Fc gamma receptor", "summary": "Receptor for IgG on monocytes.", "domain": "immunology"}],
        claims=[{"concept": "Antibody-dependent enhancement", "confidence": 0.8,
                 "text": "Secondary infection with a heterologous serotype increased the risk of severe dengue.",
                 "sources": [f"doi:{ADE_DOI}", "doi:10.9999/invented.0001"]},
                {"concept": "Fc gamma receptor", "text": "Fc gamma receptors mediate uptake of antibody-coated virus.",
                 "sources": []}],
        relations=[{"source": "Fc gamma receptor", "relation": "part_of", "target": "Antibody-dependent enhancement",
                    "confidence": 0.9},
                   {"source": "Antibody-dependent enhancement", "relation": "causes", "target": "Fc gamma receptor",
                    "sources": [f"doi:{ADE_DOI}"]}],
        questions=["Do vaccines trigger ADE?"], project="Dengue review")
    assert "doi:10.9999/invented.0001" in saved and "Not cited" in saved
    assert "Fc gamma receptor (new)" in saved and "Claims added: 2" in saved
    session = app.db.one("SELECT * FROM notes WHERE type = 'conversation' AND title LIKE 'Claude — ADE in dengue%'")
    text = (Path(app.config.vault.path) / session["path"]).read_text(encoding="utf-8")
    assert "## Question" in text and "Why is ADE dangerous in dengue?" in text
    assert "- [ ] Do vaccines trigger ADE?" in text and "[[Fc gamma receptor]]" in text
    assert parse_note(text, "x").frontmatter["projects"] == ["[[Dengue review]]"]

    ade = (Path(app.config.vault.path) / "01 - Knowledge/Antibody-dependent enhancement.md").read_text(encoding="utf-8")
    claim_line = next(line for line in ade.splitlines() if "heterologous serotype increased" in line)
    # The cited abstract states the claim, so the claim check makes it source-supported (Claude's word alone would not)
    assert "[status:: source-supported]" in claim_line and "[by:: ai/claude-mcp]" in claim_line
    assert "supports:: " in ade and "[method:: text-match]" in ade
    source = app.db.one("SELECT n.id, n.title FROM sources s JOIN notes n ON n.id = s.note_id WHERE s.doi = ?",
                        (ADE_DOI,))
    assert source is not None and f"[^{source['id']}]" in claim_line  # cited through its source note
    assert "10.9999" not in ade
    fc = app.notes.find_by_name("Fc gamma receptor")
    fc_fm = parse_note((Path(app.config.vault.path) / fc["path"]).read_text(encoding="utf-8"), "x").frontmatter
    assert fc_fm["projects"] == ["[[Dengue review]]"] and fc_fm["status"] == "ai-generated"
    kinds = {r["kind"] for r in app.db.query("SELECT kind FROM review_items WHERE status = 'open'")}
    assert "proposed-relation" in kinds  # the causal relationship waits for the user
    assert app.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action = 'mcp-save-knowledge'") == 1
    assert pid in {r["dst_id"] for r in app.db.query("SELECT dst_id FROM links WHERE rel = 'relevant_to'")}

    # A source note already in the vault can be cited in a later session without searching again.
    t2 = SynapseTools(app)
    again = t2.save_knowledge(question="q", title="Follow-up", summary="s",
                              claims=[{"concept": "Severe dengue", "text": "Severe dengue involves plasma leakage.",
                                       "sources": [f"doi:{ADE_DOI}"]}])
    assert "Not cited" not in again

    read_only = SynapseTools(app, allow_writes=False)
    with pytest.raises(ToolError, match="turned off"):
        read_only.save_knowledge(question="q", title="t", summary="s")
    with pytest.raises(ToolError, match="sensitive"):
        t.save_knowledge(question="Patient MRN: 12345678 had dengue", title="t", summary="s")


def test_mcp_protocol_in_process(app):
    seed(app)
    from mcp import Client

    async def main():
        async with Client(build_server(app)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert {"recall", "search_knowledge", "read_note", "research_sources", "save_knowledge", "remember",
                    "update_project", "synapse_status"} <= set(tools)
            assert tools["read_note"].annotations.read_only_hint is True
            assert tools["save_knowledge"].annotations.destructive_hint is False
            assert tools["research_sources"].annotations.open_world_hint is True
            assert not any(word in name for name in tools for word in ("delete", "merge", "forget", "rename"))
            found = await client.call_tool("search_knowledge", {"query": "dengue"})
            assert "Antibody-dependent enhancement" in found.content[0].text
            refused = await client.call_tool("read_note", {"note": "Clinic shift notes"})
            assert refused.content[0].text.startswith("Refused:")
            prompts = await client.list_prompts()
            assert "research_question" in {p.name for p in prompts.prompts}

    asyncio.run(main())


def test_mcp_server_over_stdio(app, tmp_path):
    """The real program Claude Desktop starts: nothing but protocol messages may reach stdout."""
    seed(app)
    from mcp import Client, StdioServerParameters

    from synapse_os.config import save_config

    save_config(app.paths, app.config)
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "synapse_os", "--home", str(app.paths.home), "mcp"],
                                   env={"PYTHONPATH": str(root), "SYNAPSE_TESTING": "1", "PATH": "/usr/bin:/bin"},
                                   cwd=str(tmp_path))

    async def main():
        async with Client(params, read_timeout_seconds=60) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "recall" in names
            result = await client.call_tool("synapse_status", {})
            assert "no paid API calls" in result.content[0].text
            listed = await client.call_tool("search_knowledge", {"query": "severe dengue", "limit": 3})
            assert "Severe dengue" in listed.content[0].text

    asyncio.run(main())
    assert json.loads((app.paths.home / "config.json").read_text())["mcp"]["allow_writes"] is True
