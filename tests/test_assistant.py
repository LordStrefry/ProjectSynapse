"""End-to-end question pipeline: research → answer → citations → vault → memory, across providers and modes."""

import json

import httpx
import pytest

from synapse_os.research import ResearchEngine
from synapse_os.research import http as rhttp
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.fake_servers import FakeOllama
from tests.research_fixtures import ADE_DOI, Router
from tests.test_ai import FakeClaude, configure

QUESTION = "What makes antibody-dependent enhancement particularly dangerous in dengue virus infections?"
ANSWER = ("## Why ADE matters\nSecondary infection with a heterologous serotype increases the risk of severe dengue "
          "through antibody-dependent enhancement [1]. Your notes describe Fc receptor uptake [N1]. Invented [9].\n\n"
          "**Speculation:** vaccine design may need to avoid sub-neutralizing titers.\n")
EXTRACTION = {
    "title": "ADE in dengue",
    "summary": "Why antibody-dependent enhancement worsens secondary dengue.",
    "conclusions": ["Heterologous secondary infection raises severe dengue risk via ADE."],
    "concepts": [
        {"name": "Antibody-Dependent Enhancement", "type": "concept", "aliases": ["ADE"], "domain": "immunology",
         "summary": "Enhanced infection mediated by non-neutralizing antibodies.", "central": True},
        {"name": "Severe Dengue", "type": "concept", "domain": "infectious-diseases", "summary": "Dengue with plasma leakage."},
        {"name": "Peripheral Idea", "summary": "Not central, no claims."}],
    "claims": [
        {"concept": "Antibody-Dependent Enhancement", "sources": [1], "confidence": 0.85, "epistemic": "strong-evidence",
         "text": "Secondary infection with a heterologous dengue serotype increases the risk of severe dengue."},
        {"concept": "Severe Dengue", "text": "Severe dengue always follows a tertiary infection.", "confidence": 0.3}],
    "relations": [
        {"source": "Antibody-Dependent Enhancement", "relation": "increases_risk_of", "target": "Severe Dengue",
         "sources": [1], "confidence": 0.8},
        {"source": "Severe Dengue", "relation": "subtype_of", "target": "Antibody-Dependent Enhancement", "confidence": 0.9}],
    "questions": ["Does vaccine-induced immunity trigger ADE?"],
}


@pytest.fixture(autouse=True)
def no_rate_limit_waits(monkeypatch):
    monkeypatch.setattr(rhttp, "HOST_INTERVALS", {})
    monkeypatch.setattr(rhttp, "DEFAULT_INTERVAL", 0.0)


@pytest.fixture()
def research(app):
    router = Router()
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(router))
    return router


@pytest.fixture()
def ollama(app):
    with FakeOllama(reply=ANSWER, json_reply=json.dumps(EXTRACTION)) as server:
        configure(app, **{"providers.ollama.enabled": True, "providers.ollama.base_url": server.url,
                          "providers.ollama.chat_model": "qwen3:4b"})
        yield server


def read(app, rel):
    from pathlib import Path

    return (Path(app.config.vault.path) / rel).read_text(encoding="utf-8")


def seed_fc_note(app):
    write_note(app, "01 - Knowledge/Fc receptor.md",
               "---\ntype: concept\n---\n# Fc receptor\n\nFc gamma receptors on monocytes mediate uptake of "
               "antibody-coated dengue virus during antibody-dependent enhancement.\n")
    app.refresh_index()


def test_full_pipeline_with_local_model(app, research, ollama):
    seed_fc_note(app)
    events = []
    res = app.assistant.ask(QUESTION, on_event=lambda kind, data: events.append(kind))
    assert all(s["status"] in ("done", "skipped") for s in res["steps"]), res["steps"]
    assert res["provider"]["provider"] == "ollama"
    assert {"step", "token", "research", "done"} <= set(events)

    # citations: the invented [9] is removed and reported, [1] and [N1] are kept
    assert "[9]" not in res["answer"] and res["citations"]["removed"] == ["[9]"]
    assert res["citations"]["sources"] == [1] and res["citations"]["notes"] == [1]
    assert res["segment_stats"] == {"cited": 1, "synthesis": 0, "speculation": 1}
    assert res["sources"][0]["doi"] == ADE_DOI and res["sources"][0]["evidence"]

    k = res["knowledge"]
    assert len(k["sources"]) == 1 and k["sources"][0]["created"]
    titles = {c["title"]: c for c in k["concepts"]}
    assert set(titles) == {"Antibody-Dependent Enhancement", "Severe Dengue"}, "peripheral concepts become gaps, not notes"
    assert any(f["title"] == "Explore: Peripheral Idea" for f in res["follow_ups"])
    assert k["claims_added"] == 1, "the uncited low-confidence claim is not kept"

    # the concept note: AI provenance, footnote to the source note, causal relation only *proposed*
    ade = parse_note(read(app, titles["Antibody-Dependent Enhancement"]["path"]))
    assert ade.frontmatter["status"] == "ai-generated" and ade.frontmatter["aliases"] == ["ADE"]
    claim = ade.claims[0]
    # CORTEX claim check: the cited abstract states the claim, so it is source-supported and the passage is quoted
    assert claim.attrs["status"] == "source-supported" and claim.attrs["evidence"] == "rct"
    assert claim.attrs["by"] == "ai/ollama" and claim.attrs["certainty"] == "moderate"  # one trial, abstract only
    assert [e.verdict for e in claim.evidence] == ["supports"]
    assert claim.evidence[0].attrs["method"] == "text-match" and "heterologous serotype" in claim.evidence[0].quote
    assert claim.source_refs == [k["sources"][0]["id"]]
    rels = {(r.rel, r.target): r.attrs for r in ade.relations}
    assert rels[("increases_risk_of", "Severe Dengue")]["status"] == "proposed"
    severe = parse_note(read(app, titles["Severe Dengue"]["path"]))
    assert severe.relations[0].rel == "subtype_of" and severe.relations[0].attrs["status"] == "accepted"
    review = app.review.list(kind="proposed-relation")
    assert any("increases risk of" in r["title"] for r in review)

    # the conversation note: transcript with Obsidian links, conclusions, questions, sources
    conv = parse_note(read(app, k["conversation_note"]["path"]))
    assert conv.frontmatter["type"] == "conversation" and conv.frontmatter["id"] == res["conversation"]["id"]
    body = conv.body
    assert f"[^{k['sources'][0]['id']}]" in body and "([[Fc receptor]])" in body
    assert {r.target for r in conv.relations} >= {"Antibody-Dependent Enhancement", "Severe Dengue", "Fc receptor"}
    assert conv.questions[0].text == "Does vaccine-induced immunity trigger ADE?"
    assert "Heterologous secondary infection" in body

    # graph: typed links exist in the index
    links = app.db.query("SELECT rel, status FROM links WHERE src_id = ?", (titles["Antibody-Dependent Enhancement"]["id"],))
    assert ("increases_risk_of", "proposed") in {(r["rel"], r["status"]) for r in links}
    assert app.db.scalar("SELECT COUNT(*) FROM research_sessions") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (res["conversation"]["id"],)) == 2


def test_later_conversation_retrieves_earlier_knowledge_and_reuses_notes(app, research, ollama):
    first = app.assistant.ask(QUESTION)
    src_count = app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'")
    second = app.assistant.ask("Tell me more about antibody-dependent enhancement and severe dengue risk")
    assert second["conversation"]["id"] != first["conversation"]["id"]
    used = {n["title"] for n in second["notes_used"]}
    assert first["knowledge"]["conversation_note"]["title"] in used
    assert "Antibody-Dependent Enhancement" in used
    # the same paper found again is not duplicated, and concepts are reused, not copied
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == src_count
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE title = 'Antibody-Dependent Enhancement'") == 1
    assert not any(c["created"] for c in second["knowledge"]["concepts"])


def test_follow_up_in_same_conversation_uses_working_memory(app, research, ollama):
    first = app.assistant.ask(QUESTION)
    cid = first["conversation"]["id"]
    app.assistant.ask("And how does that relate to vaccines?", conversation_id=cid, research=False)
    chat = [body for path, body in ollama.requests if path == "/api/chat" and not body.get("format")]
    last_prompt = chat[-1]["messages"][-1]["content"]
    assert "CONVERSATION SO FAR" in last_prompt and QUESTION in last_prompt
    note = parse_note(read(app, first["knowledge"]["conversation_note"]["path"]))
    assert note.body.count("— You") == 2, "both exchanges are in one conversation note"


def test_extractive_mode_without_any_model(app, research):
    res = app.assistant.ask("What makes antibody-dependent enhancement dangerous in dengue?")
    assert res["provider"]["provider"] == "extractive"
    assert "no AI synthesis" in res["answer"] and res["citations"]["sources"]
    assert any("extractive mode" in w for w in res["warnings"])
    k = res["knowledge"]
    assert k["concepts"] == [] and k["claims_added"] == 0, "nothing is invented without a model"
    assert k["sources"] and k["conversation_note"]
    assert k["extraction"] == "heuristic"


def test_private_conversation_leaves_no_trace(app, research):
    notes_before = app.db.scalar("SELECT COUNT(*) FROM notes")
    cache_before = app.db.scalar("SELECT COUNT(*) FROM http_cache")
    res = app.assistant.ask("What is antibody-dependent enhancement?", private=True)
    assert res["private"] and not res["research"]["performed"]
    assert "only when you ask" in res["research"]["reason"]
    cid = res["conversation"]["id"]
    res2 = app.assistant.ask("Search the literature on ADE in dengue", conversation_id=cid, research=True)
    assert res2["research"]["performed"] and res2["private"]
    assert app.db.scalar("SELECT COUNT(*) FROM notes") == notes_before
    assert app.db.scalar("SELECT COUNT(*) FROM http_cache") == cache_before
    assert app.db.scalar("SELECT COUNT(*) FROM conversations WHERE id = ?", (cid,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM messages") == 0
    assert app.db.scalar("SELECT COUNT(*) FROM research_sessions") == 0
    assert app.db.scalar("SELECT COUNT(*) FROM discoveries") == 0
    summaries = {r["summary"] for r in app.db.query("SELECT summary FROM transmissions WHERE channel = 'research'")}
    assert summaries == {"(private conversation)"}
    assert len(app.assistant.conversations.messages(cid)) == 4
    app.assistant.conversations.delete(cid)
    with pytest.raises(LookupError):
        app.assistant.conversations.get(cid)


def test_sensitive_question_is_not_researched(app, research):
    res = app.assistant.ask("Patient MRN: 12345678 has dengue. What is ADE?")
    assert not res["research"]["performed"] and research.calls == []
    assert any("sensitive identifiers" in w for w in res["warnings"])


def test_offline_research_degrades_gracefully(app):
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(Router(offline=True)))
    res = app.assistant.ask("What is the latest news on dengue vaccines?", research=True)
    steps = {s["key"]: s["status"] for s in res["steps"]}
    assert steps["research"] == "failed" and steps["synthesize"] == "done"
    assert any("could be reached" in w for w in res["warnings"])


def test_external_provider_never_sees_notes_above_the_privacy_ceiling(app, research, monkeypatch):
    configure(app, **{"providers.claude_code.enabled": True, "providers.ollama.enabled": False})
    fake = FakeClaude(result="Answer citing [1].")
    app.ai.providers["claude_code"]._run = fake
    write_note(app, "07 - Personal/Thesis plan.md",
               "---\ntype: note\nprivacy: private\n---\n# Thesis plan\n\nMy confidential thesis on antibody-dependent "
               "enhancement in dengue cohorts in Nicaragua.\n")
    write_note(app, "01 - Knowledge/ADE basics.md",
               "---\ntype: concept\nprivacy: public\n---\n# ADE basics\n\nAntibody-dependent enhancement in dengue.\n")
    app.refresh_index()
    res = app.assistant.ask("What do I know about antibody-dependent enhancement in dengue?", mode="local")
    assert res["provider"]["provider"] == "claude_code"
    sent = "\n".join(kw.get("input") or "" for args, kw in fake.calls if args[1:3] != ["auth", "status"])
    assert "ADE basics" in sent and "confidential thesis" not in sent
    assert any("privacy level" in w for w in res["warnings"])
    used = {n["title"] for n in res["notes_used"]}
    assert "Thesis plan" not in used


def test_specialist_agents(app, research):
    sentinel = app.assistant.ask("What has been sent outside this computer today?", agent="sentinel")
    assert sentinel["agent"]["key"] == "sentinel" and sentinel["mode"]["key"] == "local"
    assert "System status report" in sentinel["answer"] and "Zero-cost mode: ON" in sentinel["answer"]
    assert sentinel["knowledge"]["conversation_note"] is None, "SENTINEL never writes to the vault"
    critic = app.assistant.ask("Is antibody-dependent enhancement well established in humans?", agent="critic")
    assert critic["mode"]["key"] == "critical" and critic["research"]["performed"]


def test_remember_off_and_chit_chat_write_nothing(app, research):
    before = app.db.scalar("SELECT COUNT(*) FROM notes")
    app.assistant.ask("What is antibody-dependent enhancement?", remember=False, research=False)
    app.assistant.ask("Is it?", research=False)
    assert app.db.scalar("SELECT COUNT(*) FROM notes") == before


def test_conversation_deletion_cascades(app, research, ollama):
    res = app.assistant.ask(QUESTION)
    cid = res["conversation"]["id"]
    path = res["knowledge"]["conversation_note"]["path"]
    out = app.assistant.conversations.delete(cid)
    assert out["note"] == path
    assert app.db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM messages_fts WHERE conversation_id = ?", (cid,)) == 0
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE id = ?", (cid,)) == 0
    assert any(app.paths.trash_dir.rglob("*.md")), "the note is recoverable from SYNAPSE's trash"
