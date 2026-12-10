"""The graph and discovery dashboard over the web API: scopes, errors, approval and recovery of research jobs."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from synapse_os.server import create_app
from synapse_os.util import dumps, iso, new_id
from tests.test_graph import seed
from tests.test_server import BASE, CSRF, pair

READ_ONLY = ["read"]
NO_ASK = ["read", "write"]


@pytest.fixture()
def api(app, tmp_path):
    with TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE) as client:
        yield client


def ids(app) -> dict[str, str]:
    return {r["title"]: r["id"] for r in app.db.query("SELECT id, title FROM notes")}


def test_graph_modes_over_the_api(app, api):
    seed(app)
    reader = pair(api, scopes=READ_ONLY, name="Phone")
    writer = {**pair(api, scopes=NO_ASK, name="Laptop"), **CSRF}
    n = ids(app)

    assert api.get("/api/graph/overview").status_code == 401
    universe = api.get("/api/graph/overview", headers=reader).json()
    assert universe["clusters"] and universe["counts"]["notes"] == 11

    virology = api.get("/api/graph/subgraph", params={"domain": "virology"}, headers=reader).json()
    assert {x["title"] for x in virology["nodes"]} >= {"Dengue", "Dengue virus", "Flaviviridae"}
    assert all(x["domain"] == "virology" for x in virology["nodes"])
    assert api.get("/api/graph/subgraph", params={"min_strength": 2}, headers=reader).status_code == 422

    focus = api.get(f"/api/graph/node/{n['Dengue']}", params={"depth": 2}, headers=reader).json()
    assert {x["title"]: x["hop"] for x in focus["nodes"]}["Flaviviridae"] == 2
    assert api.get("/api/graph/node/knw_nothing", headers=reader).status_code == 404
    assert api.get(f"/api/graph/node/{n['Dengue']}", params={"depth": 9}, headers=reader).status_code == 422

    found = api.get("/api/graph/paths", params={"source": n["Flaviviridae"], "target": n["Aedes aegypti"]},
                    headers=reader).json()
    assert found["paths"][0]["text"].startswith("Flaviviridae —has component→ Dengue virus —causes→ Dengue")
    assert api.get("/api/graph/paths", params={"source": "knw_x", "target": n["Dengue"]},
                   headers=reader).status_code == 404

    assert api.get("/api/graph/timeline", headers=reader).json()["series"]
    research = api.get(f"/api/graph/research/{n['Dengue']}", headers=reader).json()
    assert research["summary"]["contradictions"]
    project = api.get(f"/api/graph/project/{n['Thesis']}", headers=reader).json()
    assert any(x["title"] == "Serotype modelling" and x["in_project"] for x in project["nodes"])
    assert api.get("/api/graph/suggestions", headers=reader).json()["suggestions"]
    assert "missing_notes" in api.get("/api/graph/stats", headers=reader).json()

    # Saving the layout changes data, so it needs the write scope (and the anti-forgery header).
    body = {"positions": [{"id": n["Dengue"], "x": 10, "y": 20}]}
    assert api.put("/api/graph/positions", json=body, headers={**reader, **CSRF}).status_code == 403
    assert api.put("/api/graph/positions", json=body, headers=writer).json() == {"saved": 1}
    node = next(x for x in api.get(f"/api/graph/node/{n['Dengue']}", headers=reader).json()["nodes"]
                if x["id"] == n["Dengue"])
    assert node["position"] == {"x": 10.0, "y": 20.0, "z": None}


def test_discovery_dashboard_over_the_api(app, api, monkeypatch):
    seed(app)
    reader = {**pair(api, scopes=READ_ONLY, name="Phone"), **CSRF}
    writer = {**pair(api, scopes=NO_ASK, name="Laptop"), **CSRF}
    asker = {**pair(api, name="Desktop"), **CSRF}

    assert api.post("/api/discoveries/refresh", headers=reader).status_code == 403
    refreshed = api.post("/api/discoveries/refresh", headers=writer).json()
    assert refreshed["created"] > 0 and refreshed["open"] == refreshed["created"]
    dashboard = api.get("/api/discoveries", params={"limit": 200}, headers=reader).json()
    assert dashboard["refreshed"] == refreshed["refreshed"] and dashboard["counts"]["new"] == refreshed["open"]
    items = {i["kind"]: i for i in dashboard["items"]}
    gap, question, connection = items["gap"], items["question"], items["connection"]

    # Approving can start research, so it needs the "ask" scope, like asking a question does.
    assert api.post(f"/api/discoveries/{gap['id']}/approve", json={}, headers=writer).status_code == 403
    assert api.post(f"/api/discoveries/{gap['id']}/approve", json={"mode": "telepathy"},
                    headers=asker).status_code == 400
    assert api.post("/api/discoveries/dsc_missing/approve", json={}, headers=asker).status_code == 404

    kept = api.post(f"/api/discoveries/{question['id']}/approve", json={"research": False}, headers=asker).json()
    assert kept["status"] == "approved"
    again = api.post(f"/api/discoveries/{question['id']}/approve", json={"research": False}, headers=asker)
    assert again.status_code == 409 and "already approved" in again.json()["error"]

    asked = []
    monkeypatch.setattr(app.assistant, "ask", lambda q, **o: asked.append((q, o)) or
                        {"conversation": {"id": "cnv_9"}, "research": {"performed": True}})
    started = api.post(f"/api/discoveries/{gap['id']}/approve", json={"mode": "deep", "question": "What is ADE?"},
                       headers=asker).json()
    job_id = started["data"]["job"]
    deadline = time.monotonic() + 10
    while api.get(f"/api/jobs/{job_id}", headers=reader).json()["status"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert asked == [("What is ADE?", {"agent": "explorer", "mode": "deep", "research": True})]
    researched = api.get("/api/discoveries", params={"status": "researched"}, headers=reader).json()["items"]
    assert [i["id"] for i in researched] == [gap["id"]] and researched[0]["data"]["conversation_id"] == "cnv_9"

    assert api.post(f"/api/discoveries/{connection['id']}/dismiss", json={"reason": "no"},
                    headers=reader).status_code == 403
    dismissed = api.post(f"/api/discoveries/{connection['id']}/dismiss", json={"reason": "no"}, headers=writer).json()
    assert dismissed["status"] == "dismissed" and dismissed["feedback"]["reason"] == "no"
    rated = api.post(f"/api/discoveries/{gap['id']}/feedback", json={"useful": True}, headers=writer).json()
    assert rated["feedback"]["useful"] is True
    interests = {i["key"]: i["weight"] for i in api.get("/api/discoveries", headers=reader).json()["interests"]}
    assert interests["kind:gap"] > 0 > interests["kind:connection"]


def test_two_approvals_start_one_research_job(app, monkeypatch):
    seed(app)
    app.discovery.refresh()
    gap = app.discovery.list(kind="gap")[0]
    release = threading.Event()
    calls = []

    def slow_ask(question, **options):
        calls.append(question)
        release.wait(5)
        return {"conversation": {"id": "cnv_1"}, "research": {"performed": True}}

    monkeypatch.setattr(app.assistant, "ask", slow_ask)
    outcomes, barrier = [], threading.Barrier(4)

    def click():
        barrier.wait()
        try:
            outcomes.append(app.discovery.approve(gap["id"])["status"])
        except ValueError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=click) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    release.set()
    assert outcomes.count("researching") == 1, outcomes
    assert all("already" in o for o in outcomes if o != "researching")
    deadline = time.monotonic() + 10
    while app.discovery.get(gap["id"])["status"] == "researching":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert len(calls) == 1 and app.discovery.get(gap["id"])["status"] == "researched"


def test_concurrent_refreshes_do_not_duplicate(app):
    seed(app)
    errors = []

    def refresh():
        try:
            app.discovery.refresh()
        except Exception as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=refresh) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    keys = [r["dedupe_key"] for r in app.db.query("SELECT dedupe_key FROM discoveries")]
    assert keys and len(keys) == len(set(keys))


def test_interrupted_research_is_reported_and_can_be_retried(app):
    seed(app)
    app.discovery.refresh()
    gap = app.discovery.list(kind="gap")[0]
    # As if SYNAPSE had been stopped while the research ran: the job was marked "interrupted" on the next start.
    job_id = new_id("job", 10)
    app.db.execute("INSERT INTO jobs(id, kind, status, progress, message, created, params, error) "
                   "VALUES(?,?,?,?,?,?,?,?)", (job_id, "discovery-research", "interrupted", 0.4, "Stopped", iso(),
                                               dumps({}), "SYNAPSE was stopped while this job was running"))
    app.db.execute("UPDATE discoveries SET status = 'researching', data = json_set(data, '$.job', ?) WHERE id = ?",
                   (job_id, gap["id"]))
    # A suggestion claimed a moment ago, whose job is not recorded yet, is left alone.
    other = app.discovery.list(kind="question")[0]
    app.db.execute("UPDATE discoveries SET status = 'researching', updated = ? WHERE id = ?", (iso(), other["id"]))

    assert app.discovery.counts().get("failed") == 1
    failed = app.discovery.get(gap["id"])
    assert failed["status"] == "failed" and "stopped" in failed["data"]["error"]
    assert app.discovery.get(other["id"])["status"] == "researching"
    # A failed suggestion can be approved again.
    assert app.discovery.approve(gap["id"], research=False)["status"] == "approved"


def test_relationship_details_resolve_evidence_and_preserve_direction(app, api):
    from tests.conftest import write_note

    write_note(app, "01 - Knowledge/Receiver.md", """---
type: concept
---
# Receiver
## Relationships
- caused_by:: [[Trigger]] [status:: proposed] [by:: ai] [evidence:: Bench note] [sources:: [[Lab log]], Missing record]
""")
    write_note(app, "01 - Knowledge/Trigger.md", "---\ntype: concept\n---\n# Trigger\n")
    write_note(app, "01 - Knowledge/Lab log.md", "---\ntype: source\n---\n# Lab log\n")
    app.indexer.full_scan()
    reader = pair(api, scopes=READ_ONLY)
    note_ids = ids(app)
    focus = api.get(f"/api/graph/node/{note_ids['Receiver']}", headers=reader).json()
    edge = next(e for e in focus["edges"] if e["kind"] == "relation")
    url = f"/api/graph/edge/{edge['id']}"
    assert api.get(url).status_code == 401
    details = api.get(url, headers=reader).json()
    assert details["source_note"]["title"] == "Trigger"
    assert details["target_note"]["title"] == details["declaring_note"]["title"] == "Receiver"
    assert details["status"] == "proposed" and details["by"] == "ai" and details["evidence"] == "Bench note"
    assert details["sources"] == [
        {"reference": "[[Lab log]]", "note": {"id": note_ids["Lab log"], "title": "Lab log"}},
        {"reference": "Missing record", "note": None},
    ]
    assert api.get("/api/graph/edge/99999999", headers=reader).status_code == 404
