"""CORTEX: framing, depth, the evidence appraisal, the critique, the statistics checks and the full investigation."""

import json
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse_os.cortex.critique import critique, evidence_profile, profile_lines
from synapse_os.cortex.questions import choose_depth, frame_question
from synapse_os.cortex.stats import check_estimates, numbers_in, unsupported_numbers
from synapse_os.cortex.workflow import AGENT_NAMES, Investigation, statements_from_answer
from synapse_os.research import ResearchEngine
from synapse_os.research import http as rhttp
from tests.research_fixtures import EUROPEPMC, Router
from tests.test_ai import fake_claude  # noqa: F401 - a pytest fixture
from tests.test_nocturne import IDLE

QUESTION = "Does secondary dengue infection increase the risk of severe dengue through antibody-dependent enhancement?"
CONTRA_DOI = "10.5555/test.contra.0007"
CONTRA = {"id": "99000007", "source": "MED", "pmid": "99000007", "doi": CONTRA_DOI,
          "title": "[TEST FIXTURE] Secondary dengue infection and severe dengue in a paediatric cohort",
          "pubYear": "2021", "pubTypeList": {"pubType": ["Journal Article"]},
          "abstractText": "In this cohort of 2,400 children, secondary dengue infection with a heterologous serotype did "
                          "not increase the risk of severe dengue (aOR 1.05, 95% CI 0.80-1.38) after adjustment for "
                          "age and serotype."}


@pytest.fixture(autouse=True)
def no_rate_limit_waits(monkeypatch):
    monkeypatch.setattr(rhttp, "HOST_INTERVALS", {})
    monkeypatch.setattr(rhttp, "DEFAULT_INTERVAL", 0.0)


class DissentRouter(Router):
    """The usual fixtures, plus a disagreeing cohort study for searches that look for conflicting evidence."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        if request.url.host == "www.ebi.ac.uk" and ("conflicting" in query or "no association" in query):
            self.calls.append(str(request.url))
            body = {"resultList": {"result": [CONTRA, *EUROPEPMC["resultList"]["result"][:1]]}}
            return httpx.Response(200, content=json.dumps(body).encode(), headers={"content-type": "application/json"})
        return super().__call__(request)


@pytest.fixture()
def research(app):
    router = DissentRouter()
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(router))
    return router


def note_text(app, result) -> str:
    note = result["knowledge"]["conversation_note"]
    return (app.fs.root / note["path"]).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------- framing and depth
def test_questions_are_framed_by_form_reasoning_and_domain():
    f = frame_question(QUESTION)
    assert f.form == "effect" and f.scientific
    assert "causal" in f.reasoning and "inductive" in f.reasoning
    assert {"virology", "immunology"} & set(f.domains)
    mech = frame_question("What makes antibody-dependent enhancement particularly dangerous in dengue virus infections?")
    assert mech.form == "mechanism" and {"causal", "abductive"} <= set(mech.reasoning)
    astro = frame_question("Could microbial survival in extreme environments inform the search for life on Mars?")
    assert "analogical" in astro.reasoning
    assert frame_question("What is the prevalence of latent tuberculosis in health care workers?").form == "frequency"
    hobby = frame_question("Help me design a 3D-printable storage box for eight Commander decks.")
    assert not hobby.scientific


def test_the_strategist_scales_the_investigation_to_the_question():
    f = frame_question(QUESTION)
    assert choose_depth(f, requested=None, mode=None, agent="core")[0] == "standard"
    assert choose_depth(f, requested=None, mode="critical", agent="core")[0] == "deep"
    assert choose_depth(f, requested=None, mode=None, agent="critic")[0] == "deep"
    assert choose_depth(f, requested="quick", mode="critical", agent="core")[0] == "quick", "your choice wins"
    assert choose_depth(f, requested=None, mode=None, agent="core", private=True)[0] == "quick"
    assert choose_depth(frame_question("What is a confidence interval?"), requested=None, mode=None,
                        agent="core")[0] == "quick"
    hobby = frame_question("Help me design a 3D-printable storage box for eight Commander decks.")
    depth, reason = choose_depth(hobby, requested=None, mode=None, agent="core")
    assert depth == "quick" and "not a scientific question" in reason


# ---------------------------------------------------------------------------------------------- FORGE
def test_forge_recomputes_intervals_and_p_values():
    ok = check_estimates("Risk increased (OR 2.1, 95% CI 1.3-3.4).")[0]
    assert ok.verdict == "consistent" and ok.significant and ok.implied_p == pytest.approx(0.0025, abs=0.001)
    hr = check_estimates("HR, 1.20; 95% CI, 1.05-1.37; P=0.007")[0]
    assert hr.verdict == "consistent" and hr.p_consistent is True
    outside = check_estimates("aOR 3.5 (95% CI 1.2-2.9)")[0]
    assert outside.verdict == "check" and not outside.inside
    asym = check_estimates("The adjusted odds ratio was 2.10 (95% CI: 1.30–6.40), p = 0.002.")[0]
    assert asym.verdict == "check" and asym.symmetric is False and asym.p_consistent is False
    wrong_p = check_estimates("RR 0.80 (0.60 to 1.10), p<0.001")[0]
    assert wrong_p.verdict == "check" and not wrong_p.significant
    diff = check_estimates("mean difference −2.3 (95% CI −3.1 to −1.5)")[0]
    assert diff.kind == "difference" and diff.verdict == "consistent"
    ve = check_estimates("Vaccine efficacy was 80.2% (95% CI 73.3–85.3) against confirmed dengue.")[0]
    assert ve.kind == "efficacy" and ve.verdict == "consistent" and ve.estimate == pytest.approx(0.198)
    assert check_estimates("children aged 5 or 10 (2-15) were enrolled") == [], "the English word 'or' is not an OR"


def test_forge_finds_numbers_that_no_source_contains():
    assert numbers_in("Risk rose 2.1-fold [1] in 4 serotypes; 390 million infections in 2010; 25% of cases [N2].") \
        == ["2.1", "390", "25%"]
    missing = unsupported_numbers("Risk rose 2.1-fold and 47% of patients [1] had severe dengue in 2019.",
                                  ["OR 2.1, 95% CI 1.3-3.4", "an estimated 390 million infections"])
    assert missing == ["47%"]


# ---------------------------------------------------------------------------------------------- CRITIC
def _entries(*designs, abstract="Dengue cases were followed for two years."):
    return [{"n": i, "title": f"Study {i}", "design": d, "abstract": abstract, "year": 2020, "peer_reviewed": True}
            for i, d in enumerate(designs, start=1)]


def test_the_critic_flags_causal_wording_on_observational_evidence():
    entries = _entries("cohort", "case-control")
    profile = evidence_profile(entries, cited={1, 2}, year=2026)
    assert any("No randomized trial" in line for line in profile_lines(profile))
    segments = [{"label": "cited", "text": "Secondary infection causes severe dengue [1][2]."},
                {"label": "synthesis", "text": "This is why vaccines must be designed carefully."}]
    findings = critique(frame=frame_question(QUESTION).as_dict(), answer=" ".join(s["text"] for s in segments),
                        segments=segments, entries=entries, cited=[1, 2], claims=[], profile=profile, research={},
                        provider="ollama")
    keys = {f.key: f for f in findings}
    assert "causal-language" in keys and keys["causal-language"].reasoning == "causal"
    assert "confounding" in keys, "no abstract mentions adjustment"
    # The same words from an extractive answer are the sources' own: not the model overreaching.
    quiet = critique(frame=frame_question(QUESTION).as_dict(), answer="", segments=segments, entries=entries,
                     cited=[1, 2], claims=[], profile=profile, research={}, provider="extractive")
    assert "causal-language" not in {f.key for f in quiet}


def test_the_critic_flags_indirect_retracted_and_unreviewed_evidence():
    entries = _entries("animal")
    entries[0].update(peer_reviewed=False, retracted=True)
    profile = evidence_profile(entries, cited={1}, year=2026)
    findings = critique(frame=frame_question("Does drug X protect patients against severe dengue?").as_dict(),
                        answer="Drug X protected macaques [1].", segments=[{"label": "cited", "text": "x [1]"}],
                        entries=entries, cited=[1], claims=[], profile=profile, research={}, provider="ollama")
    keys = [f.key for f in findings]
    assert keys[0] == "retracted", "important findings come first"
    assert {"preclinical-only", "preprint-only", "single-study"} <= set(keys)
    assert any("RETRACTED" in line for line in profile_lines(profile))


def test_cited_statements_are_extracted_for_testing():
    segments = [{"label": "cited", "text": "> “Secondary dengue infection with a heterologous serotype increased the "
                 "risk of severe dengue.” [1]"}, {"label": "synthesis", "text": "Unrelated synthesis paragraph here."}]
    out = statements_from_answer(segments)
    assert out and out[0]["text"].startswith("Secondary dengue infection") and "[1]" not in out[0]["text"]


# ---------------------------------------------------------------------------------------------- the investigation
def test_a_standard_investigation_appraises_and_writes_the_appraisal(app, research):
    result = app.cortex.ask(QUESTION, reasoning="standard", research=True)
    cx = result["cortex"]
    assert cx["depth"] == "standard" and "not an expert" in cx["label"]
    steps = {s["key"]: s for s in cx["steps"]}
    assert [s["key"] for s in cx["steps"]][:3] == ["frame", "plan", "safeguards"]
    assert steps["contradictions"]["status"] == "skipped" and "standard" in steps["contradictions"]["detail"]
    assert steps["claims"]["status"] == "skipped"
    ran = {s["agent_name"] for s in cx["steps"] if s["status"] != "skipped"}
    assert ran >= {"CORE", "STRATEGIST", "SENTINEL", "ARCHIVIST", "SCHOLAR", "MENTOR", "CRITIC", "FORGE",
                   "CARTOGRAPHER", "EXPLORER"}
    assert all(s["provider"] == "deterministic" for s in cx["steps"] if s["key"] != "synthesis")
    assert cx["evidence"] and "randomized trial" in cx["evidence"][0]
    assert "antibody-dependent enhancement" in (cx["prerequisites"]["missing"])
    text = note_text(app, result)
    assert "## CORTEX appraisal" in text and "not an expert or formal GRADE review" in text
    assert "**Evidence**" in text and "**Causal considerations**" in text
    # The appraisal is kept with the message, so it is still there when the conversation is opened again.
    msgs = app.assistant.conversations.messages(result["conversation"]["id"])
    assert msgs[-1]["meta"]["cortex"]["depth"] == "standard"
    # Asking again replaces this question's appraisal instead of adding a second one.
    app.cortex.ask(QUESTION, reasoning="standard", research=True, conversation_id=result["conversation"]["id"])
    assert note_text(app, result).count("### ") - text.count("### ") == 2, "only the new transcript entries"
    gaps = {g["topic"] for g in app.nocturne.gaps.list()}
    assert "antibody-dependent enhancement" in gaps


def test_a_deep_investigation_finds_and_records_disagreeing_evidence(app, research):
    result = app.cortex.ask(QUESTION, reasoning="deep", research=True)
    cx = result["cortex"]
    steps = {s["key"]: s for s in cx["steps"]}
    assert steps["contradictions"]["status"] == "warning", steps["contradictions"]["detail"]
    contra = cx["contradictions"]["contradicting"]
    assert contra and contra[0]["doi"] == CONTRA_DOI and "did not increase" in (contra[0]["quote"] or "")
    assert contra[0]["source_note"]["id"], "the disagreeing source is kept in the vault"
    assert cx["findings"][0]["key"] == "contradicting-evidence" and cx["findings"][0]["severity"] == "important"
    assert any("conflicting" in url for url in research.calls)
    text = note_text(app, result)
    assert "**Disagreeing evidence**" in text and "did not increase" in text
    kinds = [r["kind"] for r in app.db.query("SELECT kind FROM review_items WHERE status = 'open'")]
    assert "contradiction" in kinds
    # FORGE recomputed the disagreeing study's own estimate when it was among the sources it read.
    assert steps["numbers"]["status"] in ("done", "warning")


def test_private_questions_are_not_appraised_or_saved(app, research):
    result = app.cortex.ask(QUESTION, private=True, research=True)
    cx = result["cortex"]
    assert cx["depth"] == "quick" and "private" in cx["depth_reason"]
    assert result["knowledge"]["conversation_note"] is None
    forced = app.cortex.ask(QUESTION, private=True, research=True, reasoning="deep")
    steps = {s["key"]: s for s in forced["cortex"]["steps"]}
    assert steps["contradictions"]["status"] == "skipped" and "private" in steps["contradictions"]["detail"]
    assert steps["update"]["status"] == "skipped" and steps["open-questions"]["status"] == "skipped"
    assert app.db.scalar("SELECT COUNT(*) FROM knowledge_gaps") == 0


class ScriptedClaude:
    """A fake Claude Code CLI whose answer depends on what it was asked."""

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kw):
        prompt = kw.get("input") or ""
        self.calls.append(prompt)
        if args[1:3] == ["auth", "status"]:
            return subprocess.CompletedProcess(args, 0, stdout="Login method: Claude Max account\n", stderr="")
        if "ANSWER TO REVISE" in prompt:
            text = ("Secondary dengue infection is associated with severe dengue [1], but these sources do not "
                    "establish that it causes it.")
        else:
            text = ("Secondary dengue infection causes severe dengue through antibody-dependent enhancement [1]. "
                    "About 47% of severe cases follow a second infection [2].\n\nThis explains why vaccines matter.")
        out = {"type": "result", "subtype": "success", "is_error": False, "result": text, "total_cost_usd": 0.0,
               "usage": {"input_tokens": 50, "output_tokens": 9}, "modelUsage": {}}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(out), stderr="")


def test_the_model_sees_the_appraisal_and_revises_after_the_critique(app, research, fake_claude):  # noqa: F811
    scripted = ScriptedClaude()
    app.ai.providers["claude_code"]._run = scripted
    result = app.cortex.ask(QUESTION, reasoning="deep", research=True)
    answer_prompt = next(p for p in scripted.calls if "QUESTION:" in p and "ANSWER TO REVISE" not in p)
    assert "EVIDENCE APPRAISAL (computed by SYNAPSE" in answer_prompt and "randomized trial" in answer_prompt
    cx = result["cortex"]
    keys = {f["key"] for f in cx["findings"]}
    assert "numbers-unsupported" in keys, "47% appears in no source"
    rev = cx["final"]["revision"]
    assert rev["text"].startswith("Secondary dengue infection is associated") and rev["provider"] == "claude_code"
    final = {s["key"]: s for s in cx["steps"]}["final"]
    assert final["provider"] != "deterministic"
    text = note_text(app, result)
    assert "**Revised answer**" in text and "do not establish" in text
    assert result["answer"].startswith("Secondary dengue infection causes"), "the original answer is kept as asked"


def test_the_ask_api_takes_a_reasoning_depth(app, research, tmp_path):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    client = TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)
    headers = pair(client, scopes=["read", "ask", "write"])
    bad = client.post("/api/ask", json={"question": QUESTION, "reasoning": "maximal", "stream": False},
                      headers={**headers, **CSRF})
    assert bad.status_code == 400
    ok = client.post("/api/ask", json={"question": QUESTION, "reasoning": "standard", "stream": False,
                                       "research": True}, headers={**headers, **CSRF})
    assert ok.status_code == 200, ok.text
    assert ok.json()["cortex"]["depth"] == "standard"
    with client.stream("POST", "/api/ask", json={"question": QUESTION, "reasoning": "standard", "research": True},
                       headers={**headers, **CSRF}) as resp:
        body = "".join(resp.iter_text())
    assert "event: cortex-step" in body and body.rindex("event: done") > body.rindex("event: cortex-step")


def test_research_tasks_run_the_investigation_in_checkpointed_stages(app, research):
    noc = app.nocturne
    noc.sensors.read = lambda fresh=False: IDLE
    task = noc.submit(QUESTION)["task"]
    noc.run_pending()
    done = noc.store.require(task["id"])
    assert done["state"] in ("completed", "flagged"), done["message"]
    stages = done["checkpoint"]["stages"]
    assert {"answer", "critique", "verify", "gaps", "appraisal", "follow-up"} <= set(stages)
    assert stages["answer"]["cortex"]["depth"] == "deep"
    assert stages["critique"]["contradictions"]["contradicting"], "the disagreeing cohort study was found"
    assert done["state"] == "flagged"
    text = (app.fs.root / app.notes.get_row(done["note_id"])["path"]).read_text(encoding="utf-8")
    assert "## CORTEX appraisal" in text and "## Research report" in text
    # Resuming from the checkpoint does not repeat the work: the stages are skipped.
    inv = Investigation.restore(app, stages["critique"])
    assert inv.depth == "deep" and inv.state["findings"]


def test_every_agent_has_a_step():
    from synapse_os.agents.registry import AGENTS

    assert set(AGENT_NAMES) <= set(AGENTS)
