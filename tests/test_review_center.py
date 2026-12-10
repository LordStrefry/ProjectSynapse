"""The review center: flags from research and CORTEX, decisions that act on tasks and gaps, filters and snoozing."""

import pytest
from fastapi.testclient import TestClient

from synapse_os.knowledge.curation import CurationError
from synapse_os.nocturne.gaps import FOUNDATION_MENTIONS
from tests.test_nocturne import IDLE


@pytest.fixture()
def noc(app):
    svc = app.nocturne
    svc.sensors.read = lambda fresh=False: IDLE
    return svc


def open_items(app, kind):
    return [i for i in app.review.list("open") if i["kind"] == kind]


def test_approving_or_cancelling_research_from_the_review_center(app, noc):
    gap, _ = noc.gaps.record("vault-gap", "Fc gamma receptors", relevance=0.6)
    parent = noc.submit("What makes antibody-dependent enhancement dangerous in dengue?")["task"]
    first, _ = noc.subtask(parent, "What are Fc gamma receptors?", kind="question", origin="gap", origin_ref=gap["id"])
    second, _ = noc.subtask(parent, "What is original antigenic sin?", kind="question", origin="gap")
    assert first["state"] == second["state"] == "awaiting-approval"
    items = {i["data"]["task_id"]: i for i in open_items(app, "approval-required")}
    assert app.curation.actions_for_item(items[first["id"]])["accept"] == "Approve and run it"
    out = app.curation.apply_review(items[first["id"]], "accept")
    assert out["result"]["task"]["state"] == "queued" and out["item"]["status"] == "resolved"
    out = app.curation.apply_review(items[second["id"]], "reject")
    assert out["result"]["task"]["state"] == "cancelled"
    with pytest.raises(CurationError):
        app.curation.apply_review(app.review.get(items[first["id"]]["id"]), "accept")  # already decided


def test_a_failed_task_can_be_retried_from_the_review_center(app, noc):
    task = noc.submit("Investigate contradictions in dengue vaccine efficacy estimates")["task"]
    noc.store.set_state(task["id"], "failed", "boom", only_from=None)
    app.review.add("research-failure", "Research failed: x", "boom", dedupe_key=f"task-failed:{task['id']}",
                   data={"task_id": task["id"]})
    item = open_items(app, "research-failure")[0]
    out = app.curation.apply_review(item, "accept")
    assert out["result"]["task"]["state"] in ("queued", "waiting")


def test_a_subject_that_keeps_coming_up_is_flagged_as_a_missing_foundation(app, noc):
    for i in range(FOUNDATION_MENTIONS):
        gap, _ = noc.gaps.record("vault-gap", "Fc gamma receptors", detail=f"question {i}", relevance=0.3)
        assert bool(open_items(app, "missing-foundation")) == (i + 1 >= FOUNDATION_MENTIONS)
    item = open_items(app, "missing-foundation")[0]
    assert item["data"]["gap_id"] == gap["id"] and "came up in 3 questions" in item["detail"]
    out = app.curation.apply_review(item, "accept")
    task = noc.store.require(out["result"]["task"]["id"])
    assert task["request"] == "What is Fc gamma receptors?" and task["origin"] == "user"
    assert task["state"] == "queued", "you asked for it, so it needs no approval"
    assert noc.gaps.get(gap["id"])["status"] == "queued"


def test_a_contradiction_about_no_saved_claim_offers_no_claim_decision(app):
    app.review.add("contradiction", "Disagreeing evidence: x", "y", dedupe_key="cortex-contra:x",
                   data={"claim": "x", "source": "Study"})
    item = open_items(app, "contradiction")[0]
    assert set(app.curation.actions_for_item(item)) == {"done", "dismiss"}
    with pytest.raises(CurationError):
        app.curation.apply_review(item, "accept")
    assert app.curation.apply_review(item, "done")["item"]["status"] == "resolved"


def test_review_api_filters_summarizes_and_snoozes(app, noc, tmp_path):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    noc.submit("What makes antibody-dependent enhancement dangerous in dengue?")
    parent = noc.store.list()[0]
    noc.subtask(parent, "What are Fc gamma receptors?", kind="question", origin="gap")
    app.review.add("methodological-weakness", "Causal wording on observational evidence", "z",
                   dedupe_key="cortex:test", origin="cortex")
    client = TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)
    headers = {**pair(client, scopes=["read", "write", "ask"]), **CSRF}
    body = client.get("/api/review", params={"category": "approval"}, headers=headers).json()
    assert [i["kind"] for i in body["items"]] == ["approval-required"]
    assert body["items"][0]["actions"]["accept"] == "Approve and run it"
    assert body["summary"]["categories"]["approval"]["open"] == 1 and body["summary"]["total"] >= 2
    cortex = client.get("/api/review", params={"origin": "cortex"}, headers=headers).json()["items"]
    assert [i["kind"] for i in cortex] == ["methodological-weakness"]
    res = client.post(f"/api/review/{cortex[0]['id']}/snooze", json={"days": 3}, headers=headers)
    assert res.status_code == 200 and res.json()["item"]["snoozed_until"]
    assert client.get("/api/review", params={"origin": "cortex"}, headers=headers).json()["items"] == []
    shown = client.get("/api/review", params={"origin": "cortex", "snoozed": True}, headers=headers).json()["items"]
    assert len(shown) == 1
    assert client.post("/api/review/rev_missing/snooze", json={"days": 3}, headers=headers).status_code == 404
