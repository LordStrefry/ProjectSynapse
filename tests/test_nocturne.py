"""NOCTURNE: the persistent research queue, its limits, its scheduler and the gaps it records."""

import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse_os.ai.base import AIRequest
from synapse_os.ai.router import ModelBudget, model_budget
from synapse_os.nocturne import handlers as nhandlers
from synapse_os.nocturne.gates import Reading, evaluate, in_window
from synapse_os.nocturne.store import TaskError, dedupe_key, next_run
from synapse_os.research import ResearchEngine
from synapse_os.research import http as rhttp
from synapse_os.util import iso, utcnow
from tests.research_fixtures import Router
from tests.test_ai import fake_claude  # noqa: F401 - a pytest fixture

QUESTION = "What makes antibody-dependent enhancement dangerous in dengue virus infections?"
IDLE = Reading(cpu_percent=5.0, memory_percent=20.0, on_battery=False, battery_percent=None, idle_seconds=None,
               fullscreen=None, gpu=[])
BUSY = Reading(cpu_percent=99.0, memory_percent=20.0, on_battery=False, idle_seconds=None, fullscreen=None, gpu=[])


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
def noc(app):
    """The research queue with a quiet computer (readings here would otherwise come from the test machine)."""
    svc = app.nocturne
    svc.sensors.read = lambda fresh=False: IDLE
    return svc


def state(noc, task_id):
    return noc.store.require(task_id)["state"]


def review_kinds(app):
    return [r["kind"] for r in app.db.query("SELECT kind FROM review_items WHERE status = 'open'")]


# ---------------------------------------------------------------------------------------------- submitting
def test_requests_are_classified_queued_and_survive_a_restart(app, noc):
    learn = noc.submit("Learn undergraduate-level biochemistry")["task"]
    monitor = noc.submit("Monitor recent publications involving antimicrobial resistance")["task"]
    question = noc.submit(QUESTION)["task"]
    tonight = noc.submit("Could Wolbachia-mediated interventions reduce dengue transmission?", when="tonight")["task"]
    assert (learn["kind"], learn["queue"], learn["level"]) == ("learn", "background", "undergraduate")
    assert (monitor["kind"], monitor["recurrence"]) == ("monitor", "weekly")
    assert (question["kind"], question["queue"], question["state"]) == ("question", "interactive", "queued")
    assert tonight["queue"] == "deep" and tonight["scheduled_for"] > iso()
    assert all(t["approved"] for t in (learn, monitor, question, tonight)), "your own requests need no approval"

    from synapse_os.app import Synapse

    again = Synapse(app.paths.home, app.config)  # a restart: a new process reading the same database
    try:
        ids = {t["id"] for t in again.nocturne.store.list(limit=50)}
        assert {learn["id"], monitor["id"], question["id"], tonight["id"]} <= ids
        events = again.nocturne.store.events(learn["id"])
        assert events[0]["kind"] == "created" and "background queue" in events[0]["message"]
    finally:
        again.db.close()


def test_polite_requests_are_classified_by_their_verb():
    from synapse_os.nocturne.planner import _LEAD, classify

    assert classify("I want to learn undergraduate biochemistry") == "learn"
    assert classify("Can you investigate dengue vaccine trials") == "investigate"
    assert classify("Please monitor antimicrobial resistance papers") == "monitor"
    assert classify("Help me study organic chemistry") == "learn"
    assert classify("What causes severe dengue?") == "question"
    assert _LEAD.sub("", "I would like you to study enzyme kinetics") == "enzyme kinetics"


def test_cancelled_tasks_do_not_count_as_finished(noc):
    task = noc.submit("Learn undergraduate biochemistry")["task"]
    noc.action(task["id"], "cancel")
    assert noc.daily_usage()["tasks_finished"] == 0


def test_the_same_request_is_not_queued_twice(noc):
    first = noc.submit("Learn undergraduate biochemistry")
    second = noc.submit("learn   Biochemistry, undergraduate")
    assert not first["duplicate"] and second["duplicate"] and second["task"]["id"] == first["task"]["id"]
    assert dedupe_key("learn", "Enzyme kinetics basics") == dedupe_key("learn", "basics of enzyme kinetic")
    assert len(noc.store.list()) == 1


def test_invalid_and_sensitive_requests_are_refused(noc):
    with pytest.raises(TaskError, match="personal identifiers"):
        noc.submit("Patient MRN: 12345678 has dengue; research their prognosis")
    with pytest.raises(TaskError):
        noc.submit("hi")
    with pytest.raises(TaskError):
        noc.submit("Learn chemistry", queue="nowhere")
    with pytest.raises(TaskError):
        noc.submit("Learn chemistry", when="sometime soon")
    with pytest.raises(TaskError, match="every 6 hours"):
        noc.submit("Monitor dengue papers", recurrence="every 1 hours")
    assert noc.store.list() == []


def test_recurrence_and_schedule_windows():
    start = datetime(2026, 3, 2, 12, 0)
    assert next_run("weekly", start).startswith("2026-03-09")
    assert next_run("every 2 days", start).startswith("2026-03-04")
    assert in_window(datetime(2026, 3, 2, 23, 0), "22:00", "07:00")
    assert not in_window(datetime(2026, 3, 2, 12, 0), "22:00", "07:00")
    assert in_window(datetime(2026, 3, 3, 6, 59), "22:00", "07:00")


def test_schedule_power_and_load_gates(app):
    cfg = app.config.nocturne
    cfg.schedule = "overnight"
    noon = datetime(2026, 3, 2, 12, 0).astimezone()
    night = datetime(2026, 3, 2, 23, 30).astimezone()
    assert not evaluate(cfg, "background", IDLE, now=noon)["ok"]
    assert evaluate(cfg, "background", IDLE, now=night)["ok"]
    assert evaluate(cfg, "interactive", IDLE, now=noon)["ok"], "questions you queued yourself ignore the schedule"
    verdict = evaluate(cfg, "background", BUSY, now=night)
    assert not verdict["ok"] and any(r["check"] == "cpu" for r in verdict["reasons"] if not r["ok"])
    assert evaluate(cfg, "background", BUSY, now=noon, force=True)["ok"], "Run now overrides schedule and load"
    on_battery = Reading(cpu_percent=5.0, memory_percent=10.0, on_battery=True)
    assert not evaluate(cfg, "deep", on_battery, now=night)["ok"]
    gaming = Reading(cpu_percent=5.0, memory_percent=10.0, on_battery=False, fullscreen=True,
                     fullscreen_detail="a full-screen game or presentation")
    assert not evaluate(cfg, "background", gaming, now=night)["ok"]
    cfg.only_when_idle = True
    unknown_idle = evaluate(cfg, "background", IDLE, now=night)
    assert not unknown_idle["ok"], "an idle time this computer cannot measure never counts as idle"


# ---------------------------------------------------------------------------------------------- running
def test_a_question_task_researches_verifies_and_writes_a_report(app, noc, research):
    task = noc.submit(QUESTION)["task"]
    ran = noc.run_pending()
    assert [r["task"] for r in ran] == [task["id"]]
    done = noc.store.require(task["id"])
    assert done["state"] in ("completed", "flagged"), done["message"]
    assert done["usage"]["requests"] == len(research.calls) > 0, "every outside request is counted"
    assert set(done["checkpoint"]["stages"]) >= {"answer", "verify", "gaps", "follow-up"}
    states = [e["state"] for e in noc.store.events(task["id"]) if e["kind"] == "state"]
    assert "retrieving" in states and "verifying" in states and states[-1] == done["state"]
    note = app.notes.get_row(done["note_id"])
    assert note["type"] == "research" and note["path"].startswith("02 - Research/")
    text = (app.fs.root / note["path"]).read_text(encoding="utf-8")
    assert "## Research report" in text and "not an expert review" in text
    assert f"{done['usage']['requests']} request(s) to free research services" in text
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") >= 1
    # the transmissions ledger shows each request, as for questions asked live
    assert app.db.scalar("SELECT COUNT(*) FROM transmissions WHERE channel = 'research'") == len(research.calls)


def test_a_learning_request_is_split_into_questions_then_summarized(app, noc, research):
    app.config.nocturne.max_subtasks = 3
    parent = noc.submit("Learn the basics of enzyme kinetics")["task"]
    noc.run_pending()
    parent = noc.store.require(parent["id"])
    children = noc.store.children(parent["id"])
    assert parent["state"] in ("completed", "flagged"), parent["message"]
    assert parent["checkpoint"]["stages"]["plan"]["method"] in ("templates", "model", "curriculum")
    questions = [c for c in children if c["origin"] == "subtask"]
    assert 1 <= len(questions) <= 3 and all(c["state"] in ("completed", "flagged") for c in questions)
    assert all(c["depth"] == 1 and c["root_id"] == parent["id"] for c in children)
    assert "synthesis" in parent["checkpoint"]["stages"]
    text = (app.fs.root / app.notes.get_row(parent["note_id"])["path"]).read_text(encoding="utf-8")
    assert "### Questions researched" in text and "- [x]" in text
    assert len({c["note_id"] for c in questions} | {parent["note_id"]}) == 1, "one research note per request"


def test_an_interrupted_task_resumes_from_its_checkpoint(app, noc, research):
    task = noc.submit(QUESTION)["task"]
    answer = {"question": QUESTION, "touched": [], "follow_ups": [], "research": {"performed": False},
              "citations": {"sources": []}, "knowledge": {}, "marker": "from before the restart"}
    # A process that died mid-task: it held the lease, and had finished the first stage.
    noc.store.update(task["id"], state="analyzing", lease_owner="12345-dead", lease_expires=iso(utcnow() +
                     timedelta(minutes=4)), checkpoint={"stages": {"answer": answer}, "flags": []})
    assert noc.recover() == [task["id"]]
    resumed = noc.store.require(task["id"])
    assert resumed["state"] == "queued" and resumed["interruptions"] == 1 and resumed["lease_owner"] is None
    noc.run_pending()
    done = noc.store.require(task["id"])
    assert done["state"] in ("completed", "flagged")
    assert done["checkpoint"]["stages"]["answer"]["marker"] == "from before the restart"
    assert research.calls == [], "the finished research stage was not repeated"


def test_a_task_that_keeps_crashing_synapse_fails(noc):
    task = noc.submit(QUESTION)["task"]
    noc.store.update(task["id"], state="retrieving", lease_owner="1-dead", lease_expires=iso(), interruptions=2)
    noc.recover()
    assert state(noc, task["id"]) == "failed"


def test_a_busy_computer_defers_background_research_until_run_now(app, noc, research):
    task = noc.submit("Learn the basics of enzyme kinetics", kind="question", queue="background")["task"]
    noc.sensors.read = lambda fresh=False: BUSY
    assert noc.run_pending() == []
    waiting = noc.store.require(task["id"])
    assert waiting["state"] == "queued" and "processor busy" in waiting["message"] and waiting["attempts"] == 0
    assert research.calls == []
    noc.action(task["id"], "run-now")
    noc.run_pending()
    assert state(noc, task["id"]) in ("completed", "flagged")


def test_failures_are_retried_with_backoff_then_reported(app, noc, monkeypatch):
    class Boom(nhandlers.Handler):
        def run(self, ctx):
            raise RuntimeError("source returned nonsense")

    monkeypatch.setitem(nhandlers.HANDLERS, "question", Boom())
    task = noc.submit(QUESTION)["task"]
    noc.run_pending()
    first = noc.store.require(task["id"])
    assert first["state"] == "queued" and first["attempts"] == 1 and "nonsense" in first["last_error"]
    assert first["next_attempt"] > iso(utcnow() + timedelta(minutes=1)), "backoff, not an immediate retry"
    assert noc.run_pending() == [], "not before the retry time"
    for _ in range(2):
        noc.store.update(task["id"], next_attempt=iso())
        noc.run_pending()
    failed = noc.store.require(task["id"])
    assert failed["state"] == "failed" and failed["attempts"] == 3
    assert "research-failure" in review_kinds(app)
    noc.action(task["id"], "retry")
    assert noc.store.require(task["id"])["attempts"] == 0


def test_no_connection_defers_instead_of_failing(app, noc):
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(Router(offline=True)))
    task = noc.submit(QUESTION)["task"]
    noc.run_pending()
    t = noc.store.require(task["id"])
    assert t["state"] == "queued" and t["attempts"] == 0 and "could be reached" in t["message"]
    assert t["next_attempt"] > iso()


def test_a_task_stops_at_its_request_budget(app, noc, research):
    app.config.nocturne.max_requests_per_task = 2
    task = noc.submit(QUESTION)["task"]
    noc.run_pending()
    t = noc.store.require(task["id"])
    assert len(research.calls) <= 2 and t["usage"]["requests"] <= 2
    assert t["state"] in ("completed", "flagged")


def test_background_research_uses_local_models_only(app, fake_claude):  # noqa: F811 - the fixture
    req = AIRequest.simple("summarize", "Enzyme kinetics describes reaction rates. Michaelis-Menten is a model.",
                           tier="advanced")
    assert app.ai.complete(req).provider == "claude_code", "Claude would be used outside the research queue"
    calls = len(fake_claude.calls)
    with model_budget(ModelBudget(10, local_only=True)):
        result = app.ai.complete(req)
    assert result.provider == "extractive" and len(fake_claude.calls) == calls
    assert any(a["provider"] == "claude_code" and a["status"] == "blocked" and "local models only" in a["reason"]
               for a in result.attempts)
    with model_budget(ModelBudget(0, local_only=False)):
        assert app.ai.complete(req).provider == "extractive", "a spent model budget falls back to no model"
    with model_budget(ModelBudget(5, local_only=False)):
        assert app.ai.complete(req).provider == "claude_code", "allowed when you allow it in the settings"


# ---------------------------------------------------------------------------------------------- control
def test_pause_resume_and_cancel_include_sub_tasks(noc):
    parent = noc.submit("Investigate recent developments in dengue vaccine research")["task"]
    child, _ = noc.subtask(parent, "What is TAK-003?", kind="question", origin="subtask")
    noc.store.update(parent["id"], state="waiting")
    noc.action(parent["id"], "pause")
    assert state(noc, parent["id"]) == "paused" and state(noc, child["id"]) == "paused"
    noc.action(parent["id"], "resume")
    assert state(noc, parent["id"]) == "waiting" and state(noc, child["id"]) == "queued"
    noc.action(parent["id"], "cancel")
    assert state(noc, parent["id"]) == "cancelled" and state(noc, child["id"]) == "cancelled"
    with pytest.raises(TaskError):
        noc.action(parent["id"], "pause")


def test_a_running_task_stops_at_the_next_stage_when_paused(app, noc, research, monkeypatch):
    task = noc.submit(QUESTION)["task"]
    original = nhandlers.answer_question

    def answer_then_pause(ctx, *a, **kw):
        out = original(ctx, *a, **kw)
        noc.action(ctx.id, "pause")  # you press Pause while the first stage runs
        return out

    monkeypatch.setattr(nhandlers, "answer_question", answer_then_pause)
    noc.run_pending()
    paused = noc.store.require(task["id"])
    assert paused["state"] == "paused" and list(paused["checkpoint"]["stages"]) == ["answer"]
    calls = len(research.calls)
    monkeypatch.setattr(nhandlers, "answer_question", original)
    noc.action(task["id"], "resume")
    noc.run_pending()
    assert state(noc, task["id"]) in ("completed", "flagged")
    # Later stages make their own requests (the search for contradicting evidence, open-access full text), but
    # none of the first stage's requests is made again.
    assert not set(research.calls[:calls]) & set(research.calls[calls:]), "resuming did not redo the research"


def test_follow_up_research_needs_approval_and_respects_the_limits(app, noc):
    cfg = app.config.nocturne
    parent = noc.submit(QUESTION)["task"]
    gap_task, reason = noc.subtask(parent, "What is the Fc gamma receptor?", kind="question", origin="gap")
    assert gap_task["state"] == "awaiting-approval" and "approval-required" in review_kinds(app)
    assert noc.run_pending(queues=("interactive",)) and state(noc, gap_task["id"]) == "awaiting-approval"
    noc.action(gap_task["id"], "approve")
    assert state(noc, gap_task["id"]) == "queued"
    assert "approval-required" not in review_kinds(app), "approving resolves the review item"
    # the same question is not queued twice, and SYNAPSE proposes at most N tasks a day
    assert noc.subtask(parent, "What is the Fc gamma receptor?", kind="question", origin="gap")[0] is None
    cfg.max_auto_tasks_per_day = 1
    none, why = noc.subtask(parent, "What is complement fixation?", kind="question", origin="gap")
    assert none is None and "daily limit" in why
    cfg.max_auto_tasks_per_day = 20
    # depth: a sub-task of a sub-task of a sub-task is refused
    deep = noc.store.require(gap_task["id"])
    deeper, _ = noc.subtask(deep, "What is IgG1?", kind="question", origin="subtask")
    assert deeper["depth"] == 2
    assert noc.subtask(deeper, "What is a heavy chain?", kind="question", origin="subtask")[0] is None
    # number of sub-tasks per task (the parent has one already)
    cfg.max_subtasks = 1
    assert noc.subtask(parent, "What is opsonization?", kind="question", origin="subtask")[0] is None


def test_autonomy_settings(app, noc):
    parent = noc.submit(QUESTION)["task"]
    app.config.nocturne.autonomy = "within-approved"
    task, _ = noc.subtask(parent, "What is antigenic sin?", kind="question", origin="gap")
    assert task["state"] == "queued" and task["approved"]
    app.config.nocturne.autonomy = "off"
    ctx = type("Ctx", (), {"service": noc, "cfg": app.config.nocturne, "task": parent})()
    out = nhandlers.follow_up(ctx, {"vault": [{"id": "gap_x", "topic": "Original antigenic sin", "new": True,
                                               "relevance": 0.9}]})
    assert out["queued"] == [] and "switched off" in out["skipped"][0]


def test_finished_research_is_not_repeated_within_the_cooldown(app, noc, research):
    task = noc.submit(QUESTION)["task"]
    noc.run_pending()
    again = noc.submit(QUESTION)
    assert not again["duplicate"] and "will run again" in again["note"], "you may always ask again yourself"
    parent = noc.store.require(task["id"])
    proposed, why = noc.subtask(parent, QUESTION, kind="question", origin="gap")
    assert proposed is None


# ---------------------------------------------------------------------------------------------- kinds
def test_monitoring_repeats_and_flags_only_new_notable_evidence(app, noc, research):
    task = noc.submit("Monitor new publications on dengue")["task"]
    noc.run_pending()
    t = noc.store.require(task["id"])
    assert t["state"] == "monitoring" and t["scheduled_for"] > iso(utcnow() + timedelta(days=6))
    assert any("FIRST_PDATE" in c for c in research.calls), "searched by publication date"
    flagged = app.db.query("SELECT title FROM review_items WHERE kind = 'emerging-development'")
    assert len(flagged) == 1 and "randomized trial" in flagged[0]["title"].lower()
    sources = app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'")
    assert t["checkpoint"]["monitor"]["seen"], "remembers what it has seen"
    note = (app.fs.root / app.notes.get_row(t["note_id"])["path"]).read_text(encoding="utf-8")
    assert "New publications in the last run" in note
    # next week's run: the same records are not added or flagged again
    noc.store.update(task["id"], scheduled_for=iso())
    noc.run_pending()
    assert app.db.scalar("SELECT COUNT(*) FROM review_items WHERE kind = 'emerging-development'") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == sources
    assert noc.store.require(task["id"])["runs"] == 2


def test_gaps_are_recorded_once_and_kept_apart(app, noc):
    gaps = noc.gaps
    a, new_a = gaps.record("vault-gap", "Fc gamma receptor")
    b, new_b = gaps.record("vault-gap", "fc  gamma receptor")
    c, _ = gaps.record("open-question", "Whether vaccine-induced antibodies cause ADE remains unclear.")
    assert new_a and not new_b and a["id"] == b["id"] and gaps.get(a["id"])["mentions"] == 2
    assert c["kind_label"] == "The literature says this is not yet known"
    from synapse_os.nocturne.gaps import unknown_statements

    text = ("Dengue has four serotypes. The mechanism of protection remains poorly understood in infants. "
            "Further studies are needed to establish correlates of protection.")
    assert len(unknown_statements(text)) == 2


# ---------------------------------------------------------------------------------------------- yielding, scheduler
def test_background_research_gives_way_to_your_questions(app, noc):
    task = noc.submit("Learn the basics of enzyme kinetics", kind="question", queue="background")["task"]
    from synapse_os.nocturne.runner import TaskContext

    ctx = TaskContext(noc, noc.store.require(task["id"]), noc.owner)
    release = threading.Event()

    def ask_yourself():
        with noc.interactive():
            release.wait(5)

    asker = threading.Thread(target=ask_yourself)
    asker.start()
    time.sleep(0.05)
    timer = threading.Timer(0.4, release.set)
    timer.start()
    waited = noc.wait_for_interactive(ctx, max_wait=5, step=0.05)
    asker.join()
    assert 0.2 <= waited < 5 and ctx.yielded == waited
    interactive_ctx = TaskContext(noc, {**ctx.task, "queue": "interactive"}, noc.owner)
    assert noc.wait_for_interactive(interactive_ctx) == 0.0


def test_the_scheduler_runs_tasks_in_one_process_only(app, noc, research):
    stop = threading.Event()
    assert noc.start(stop, poll=0.1)
    try:
        task = noc.submit(QUESTION)["task"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not noc.store.require(task["id"])["terminal"]:
            time.sleep(0.1)
        assert state(noc, task["id"]) in ("completed", "flagged")
        from synapse_os.app import Synapse

        other = Synapse(app.paths.home, app.config)
        try:
            assert other.nocturne.start(threading.Event()) is False, "a second SYNAPSE process does not run research"
            assert "another SYNAPSE process" in other.nocturne.status()["scheduler"]
        finally:
            other.db.close()
    finally:
        noc.stop()
    assert noc.status()["scheduler"] == "stopped"


def test_daily_request_limit_pauses_background_research(app, noc):
    app.config.nocturne.max_requests_per_day = 3
    for _ in range(3):
        app.sentinel.log_transmission(channel="research", destination="www.ebi.ac.uk", purpose="test")
    verdict = noc.gate("background")
    assert not verdict["ok"] and any(r["check"] == "daily-requests" for r in verdict["reasons"])
    assert noc.gate("interactive")["ok"], "questions you queued yourself are not held back by the daily limit"


# ---------------------------------------------------------------------------------------------- phone and API
def test_a_phone_can_queue_research_for_tonight(app, noc):
    device = type("Dev", (), {"id": "dev_phone", "name": "Phone", "allows": lambda self, s: s in ("read", "ask")})()
    item = {"id": "phone-item-0001", "kind": "research", "request": "Investigate dengue vaccine safety signals"}
    first = app.offline.sync(device, [item])[0]
    again = app.offline.sync(device, [item])[0]
    assert first["status"] == "queued" and again["result"]["task_id"] == first["result"]["task_id"]
    task = noc.store.require(first["result"]["task_id"])
    assert task["origin"] == "phone" and task["scheduled_for"] and task["approved"]
    assert len(noc.store.list()) == 1
    reader = type("Dev", (), {"id": "dev_ro", "name": "Tablet", "allows": lambda self, s: s == "read"})()
    refused = app.offline.sync(reader, [{**item, "id": "phone-item-0002"}])[0]
    assert refused["status"] == "refused"


def test_task_api(app, noc, tmp_path):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    client = TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)
    headers = {**pair(client, scopes=["read", "write", "ask"]), **CSRF}
    res = client.post("/api/tasks", json={"request": "Learn undergraduate-level biochemistry"}, headers=headers)
    assert res.status_code == 200, res.text
    task_id = res.json()["task"]["id"]
    assert "lease_owner" not in res.json()["task"]
    listing = client.get("/api/tasks", headers=headers).json()
    assert [t["id"] for t in listing["tasks"]] == [task_id] and listing["counts"]["waiting"] == 1
    assert client.post(f"/api/tasks/{task_id}/pause", headers=headers).json()["task"]["state"] == "paused"
    assert client.post(f"/api/tasks/{task_id}/approve", headers=headers).status_code == 409
    detail = client.get(f"/api/tasks/{task_id}", headers=headers).json()["task"]
    assert [e["kind"] for e in detail["events"]][:1] == ["created"]
    status = client.get("/api/nocturne/status", headers=headers).json()
    # three research queues plus the document-import queue (a fourth, so a long book never delays research)
    assert set(status["queues"]) == {"interactive", "background", "deep", "ingest"} and "limits" in status
    assert client.post("/api/tasks", json={"request": "Patient MRN: 12345678 dengue"},
                       headers=headers).status_code == 400
    reader = {**pair(client, scopes=["read"]), **CSRF}
    assert client.post("/api/tasks", json={"request": "Learn physics"}, headers=reader).status_code == 403
    assert client.delete(f"/api/tasks/{task_id}", headers=headers).status_code == 409, "not finished yet"
    client.post(f"/api/tasks/{task_id}/cancel", headers=headers)
    assert client.delete(f"/api/tasks/{task_id}", headers=headers).status_code == 200
    audit = [r["action"] for r in app.db.query("SELECT action FROM audit_log")]
    assert "task-submitted" in audit and "task-pause" in audit and "task-deleted" in audit


# ---------------------------------------------------------------------------------------------- search quality
def test_learning_plans_search_for_the_subject_not_for_teaching_it(app):
    from synapse_os.nocturne import planner

    plan = planner.plan(app, "Learn undergraduate-level biochemistry", kind="learn", use_model=False)
    assert plan.level == "undergraduate" and plan.topic == "biochemistry"
    for sub in plan.subquestions:
        text = " ".join([sub["question"], *sub.get("queries", [])]).lower()
        assert "undergraduate" not in text and "level" not in text, sub


def test_monitoring_searches_titles_and_abstracts():
    from synapse_os.research.connectors import EuropePMC

    assert EuropePMC.title_abstract_query("recent developments in antimicrobial resistance research") == \
        'TITLE_ABS:"antimicrobial resistance"'
    long = EuropePMC.title_abstract_query("CRISPR base editing off-target effects in embryos")
    assert long.count("TITLE_ABS:") == 6 and " AND " in long  # CRISPR, base, editing, off-target, effects, embryos


def test_weak_gap_phrases_are_not_recorded(app, noc):
    from synapse_os.nocturne.gaps import GapService

    sources = " fc gamma receptor binds igg on monocytes "
    assert GapService.plausible_topic("Fc-gamma receptor", sources)
    assert not GapService.plausible_topic("Earlier research sessions", sources)
    assert not GapService.plausible_topic("Molecular Biology majors", sources)
    assert not GapService.plausible_topic("complement cascade", sources), "the sources never use this phrase"
    answer = {"question": "q", "follow_ups": [{"kind": "gap", "title": "Explore: different undergraduate courses"}],
              "knowledge": {}, "research": {}, "citations": {}}
    assert noc.gaps.from_answer(answer, question="q")["vault"] == []
