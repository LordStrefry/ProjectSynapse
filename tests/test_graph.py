"""The knowledge graph and discovery: direction of relationships, clusters, paths, views and suggestions."""

import json
import time

import pytest

from synapse_os.schema import relation_phrase, resolve_relation
from tests.conftest import write_note


def note(app, rel, title, *, type_="concept", domain=None, body="", relationships=(), claims=(), questions=(),
         extra_fm=""):
    fm = f"---\ntitle: {title}\ntype: {type_}\n" + (f"domain: {domain}\n" if domain else "") + extra_fm + "---\n"
    text = f"{fm}# {title}\n\n{body}\n"
    if claims:
        text += "\n## Claims\n\n" + "\n".join(f"- {c}" for c in claims) + "\n"
    if relationships:
        text += "\n## Relationships\n\n" + "\n".join(f"- {r}" for r in relationships) + "\n"
    if questions:
        text += "\n## Open Questions\n\n" + "\n".join(f"- {q}" for q in questions) + "\n"
    write_note(app, rel, text)


def seed(app):
    k = "01 - Knowledge"
    note(app, f"{k}/Dengue.md", "Dengue", domain="virology",
         body="Dengue is a mosquito-borne viral infection. See [[Severe dengue]].",
         relationships=["caused_by:: [[Dengue virus]]", "transmitted_by:: [[Aedes aegypti]] [status:: accepted]"],
         claims=["Dengue has four serotypes. [status:: ai-generated] [confidence:: 0.4] ^c-four"],
         questions=["Does prior Zika infection change dengue severity?"])
    note(app, f"{k}/Dengue virus.md", "Dengue virus", domain="virology",
         body="A flavivirus. Antibody-dependent enhancement is discussed in [[Antibody-dependent enhancement]].",
         relationships=["part_of:: [[Flaviviridae]]"])
    note(app, f"{k}/Severe dengue.md", "Severe dengue", domain="infectious-diseases",
         body="Plasma leakage. Linked to [[Antibody-dependent enhancement]].",
         relationships=["contradicts:: [[Dengue]] [status:: accepted]"])
    note(app, f"{k}/Aedes aegypti.md", "Aedes aegypti", type_="entity", domain="parasitology",
         body="The main vector of dengue.", relationships=["prevents:: [[Dengue]] [status:: rejected]"])
    note(app, f"{k}/Flaviviridae.md", "Flaviviridae", domain="virology", body="A family of RNA viruses.")
    note(app, f"{k}/Wolbachia.md", "Wolbachia", domain="bacteriology",
         body="An endosymbiont that reduces virus replication in [[Aedes aegypti]].",
         relationships=["inhibits:: [[Dengue virus]] [status:: proposed] [by:: ai] [confidence:: 0.6]"])
    note(app, f"{k}/Extremophiles.md", "Extremophiles", domain="astrobiology",
         body="Microbes surviving radiation. Compare [[Antibody-dependent enhancement]]? No — see [[Wolbachia]].")
    note(app, f"{k}/Personal budget.md", "Personal budget", domain="personal-finance", body="Unlinked note.")
    note(app, "05 - Projects/Thesis.md", "Thesis", type_="project", domain="epidemiology",
         body="Objectives: model dengue in [[Dengue]] and [[Wolbachia]].",
         extra_fm="tasks: []\n")
    note(app, f"{k}/Serotype modelling.md", "Serotype modelling", domain="epidemiology",
         body="Part of my thesis.", extra_fm="projects: ['[[Thesis]]']\n")
    app.indexer.full_scan()


def test_inverse_spellings_keep_the_meaning():
    assert resolve_relation("caused_by") == ("causes", True)
    assert resolve_relation("requires") == ("prerequisite_for", True)
    assert resolve_relation("Is caused by") == ("causes", True)
    assert resolve_relation("causes") == ("causes", False)
    assert resolve_relation("leads to") == ("causes", False)
    assert relation_phrase("causes", False, "out") == "causes"
    assert relation_phrase("causes", False, "in") == "is caused by"
    assert relation_phrase("causes", True, "out") == "is caused by"
    assert relation_phrase("causes", True, "in") == "causes"


def test_graph_edges_follow_meaning_not_file(app):
    seed(app)
    graph = app.graph.graph()
    ids = {n["title"]: n["id"] for n in graph.nodes.values()}
    causes = [e for e in graph.edges if e["rel"] == "causes"]
    assert len(causes) == 1
    assert causes[0]["source"] == ids["Dengue virus"] and causes[0]["target"] == ids["Dengue"]
    assert causes[0]["declared_in"] == ids["Dengue"]
    assert not any(e["rel"] == "prevents" for e in graph.edges), "rejected relationships are not drawn"
    proposed = next(e for e in graph.edges if e["rel"] == "inhibits")
    accepted = next(e for e in graph.edges if e["rel"] == "transmitted_by")
    assert proposed["strength"] < accepted["strength"]
    assert all(n["type"] != "system" for n in graph.nodes.values())

    # The note page reads each link from its own side.
    from fastapi.testclient import TestClient

    from synapse_os.server import create_app
    from tests.test_server import BASE, pair

    with TestClient(create_app(app, static_dir=app.paths.home / "none"), base_url=BASE) as api:
        headers = pair(api)
        dengue = api.get(f"/api/notes/{ids['Dengue']}", headers=headers).json()
        out = next(link for link in dengue["outgoing"] if link["rel"] == "causes")
        assert out["label"] == "is caused by" and out["reversed"] is True
        virus = api.get(f"/api/notes/{ids['Dengue virus']}", headers=headers).json()
        incoming = next(link for link in virus["incoming"] if link["rel"] == "causes")
        assert incoming["label"] == "causes"

    # Exports carry the same orientation.
    from synapse_os.export import export_knowledge

    export_knowledge(app, app.paths.home / "x.zip", formats=("json",))
    import zipfile

    with zipfile.ZipFile(app.paths.home / "x.zip") as zf:
        name = next(n for n in zf.namelist() if n.endswith("json/relations.json"))
        relations = json.loads(zf.read(name))
    exported = next(r for r in relations if r["relation"] == "causes")
    assert exported["source"] == ids["Dengue virus"] and exported["target"] == ids["Dengue"]
    assert exported["declared_in"] == ids["Dengue"]


def test_overview_clusters_and_subgraphs(app):
    seed(app)
    overview = app.graph.overview()
    assert overview["counts"]["notes"] == 11  # the ten above and the vault's Profile note (system notes are hidden)
    clusters = {c["id"]: c for c in overview["clusters"]}
    assert sum(c["size"] for c in clusters.values()) == 11
    unlinked = [c for c in clusters.values() if c["isolated"]]
    assert sorted(c["top"][0]["title"] for c in unlinked) == ["Personal budget", "Profile"]
    assert all(c["label"] for c in clusters.values())
    biggest = overview["clusters"][0]
    sub = app.graph.subgraph(cluster=biggest["id"])
    assert sub["total"] == biggest["size"] and len(sub["nodes"]) == biggest["size"]
    assert all(e["source"] in {n["id"] for n in sub["nodes"]} for e in sub["edges"])

    virology = app.graph.subgraph(domain="virology")
    assert {n["title"] for n in virology["nodes"]} == {"Dengue", "Dengue virus", "Flaviviridae"}
    typed = app.graph.subgraph(include_links=False)
    assert typed["edges"] and all(e["kind"] == "relation" for e in typed["edges"])
    causal = app.graph.subgraph(categories=["causal"])
    assert {e["rel"] for e in causal["edges"]} == {"causes"}
    limited = app.graph.subgraph(limit=3)
    assert len(limited["nodes"]) == 3 and limited["truncated"] and limited["total"] == 11
    assert app.graph.subgraph(query="aedes")["nodes"][0]["title"] == "Aedes aegypti"
    assert app.graph.subgraph(since="2999-01-01")["nodes"] == []


def test_focus_paths_timeline_and_positions(app):
    seed(app)
    ids = {n["title"]: n["id"] for n in app.graph.graph().nodes.values()}
    focus = app.graph.neighborhood(ids["Dengue"], depth=1)
    hops = {n["title"]: n["hop"] for n in focus["nodes"]}
    assert hops["Dengue"] == 0 and hops["Dengue virus"] == 1 and "Flaviviridae" not in hops
    deeper = app.graph.neighborhood(ids["Dengue"], depth=2)
    assert {n["title"]: n["hop"] for n in deeper["nodes"]}["Flaviviridae"] == 2
    with pytest.raises(KeyError):
        app.graph.neighborhood("knw_missing")

    found = app.graph.paths(ids["Flaviviridae"], ids["Aedes aegypti"])
    best = found["paths"][0]
    assert [n["title"] for n in best["nodes"]] == ["Flaviviridae", "Dengue virus", "Dengue", "Aedes aegypti"]
    assert best["text"] == "Flaviviridae —has component→ Dengue virus —causes→ Dengue —is transmitted by→ Aedes aegypti"
    assert best["established"] is True
    weak = app.graph.paths(ids["Extremophiles"], ids["Dengue virus"])
    assert weak["paths"] and not weak["paths"][0]["established"]
    strict = app.graph.paths(ids["Extremophiles"], ids["Dengue virus"], established_only=True)
    assert strict["paths"] == [] and "established relationships only" in strict["note"]
    assert app.graph.paths(ids["Personal budget"], ids["Dengue"])["paths"] == []

    timeline = app.graph.timeline()
    assert timeline["series"][-1]["total"] + timeline["undated"] == 11

    assert app.graph.save_positions([{"id": ids["Dengue"], "x": 1.5, "y": -2, "z": None},
                                     {"id": "nope", "x": 1, "y": 1}, {"id": ids["Wolbachia"], "x": "nan", "y": 0},
                                     {"id": ids["Aedes aegypti"], "x": float("inf"), "y": 0}]) == 1
    focus = app.graph.neighborhood(ids["Dengue"])
    assert next(n for n in focus["nodes"] if n["id"] == ids["Dengue"])["position"] == {"x": 1.5, "y": -2.0, "z": None}


def test_research_and_project_views(app):
    seed(app)
    ids = {n["title"]: n["id"] for n in app.graph.graph().nodes.values()}
    research = app.graph.research_view(ids["Dengue"])
    claims = [n for n in research["nodes"] if n["type"] == "claim"]
    assert claims and claims[0]["status"] == "ai-generated"
    assert research["summary"]["contradictions"] == 1
    assert research["summary"]["claim_status"] == {"ai-generated": 1}

    project = app.graph.project_view(ids["Thesis"])
    members = {n["title"] for n in project["nodes"] if n.get("in_project")}
    assert {"Thesis", "Dengue", "Wolbachia", "Serotype modelling"} <= members


def test_link_suggestions_are_explained_hypotheses(app):
    seed(app)
    suggestions = app.graph.suggest_links(limit=50)
    assert suggestions, "notes sharing neighbours should produce suggestions"
    linked = {(e["source"], e["target"]) for e in app.graph.graph().edges}
    for s in suggestions:
        assert s["status"] == "hypothesis" and s["why"]
        assert (s["a"]["id"], s["b"]["id"]) not in linked and (s["b"]["id"], s["a"]["id"]) not in linked
    titles = {frozenset((s["a"]["title"], s["b"]["title"])) for s in suggestions}
    assert frozenset(("Aedes aegypti", "Dengue virus")) in titles  # share Dengue and Wolbachia


def test_discovery_dashboard_learns_from_feedback(app, monkeypatch):
    seed(app)
    result = app.discovery.refresh()
    assert result["created"] > 0
    items = app.discovery.list(limit=200)
    kinds = {i["kind"] for i in items}
    assert {"connection", "gap", "question", "verify", "contradiction"} <= kinds
    gap = next(i for i in items if i["kind"] == "gap")
    assert "Antibody-dependent enhancement" in gap["title"] and gap["question"]
    verify = next(i for i in items if i["kind"] == "verify")
    assert "four serotypes" in verify["title"]
    assert not app.db.query("SELECT * FROM transmissions"), "suggestions are computed locally"

    # Dismissing lowers the weight of what it was about and is never offered again.
    connection = next(i for i in items if i["kind"] == "connection")
    app.discovery.dismiss(connection["id"], reason="not interesting")
    assert app.discovery.weights()["kind:connection"] < 0
    app.discovery.refresh()
    assert app.discovery.get(connection["id"])["status"] == "dismissed"
    assert connection["id"] not in {i["id"] for i in app.discovery.list(limit=200)}
    app.discovery.feedback(gap["id"], useful=True, comment="good")
    assert app.discovery.weights()["kind:gap"] > 0

    # Approving authorises research for that one question, as a background job.
    asked = []
    monkeypatch.setattr(app.assistant, "ask", lambda q, **o: asked.append((q, o)) or
                        {"conversation": {"id": "cnv_1"}, "research": {"performed": True}})
    approved = app.discovery.approve(gap["id"])
    assert approved["status"] in ("researching", "researched")
    deadline = time.monotonic() + 10
    while app.discovery.get(gap["id"])["status"] == "researching":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    done = app.discovery.get(gap["id"])
    assert done["status"] == "researched" and done["data"]["conversation_id"] == "cnv_1"
    assert asked == [(gap["question"], {"agent": "explorer", "mode": "standard", "research": True})]
    with pytest.raises(ValueError):
        app.discovery.approve(gap["id"])
    audit = [r["action"] for r in app.db.query("SELECT action FROM audit_log")]
    assert "discovery-research-approved" in audit and "discovery-dismissed" in audit

    # When the reason disappears (the missing note gets written), the suggestion is set aside.
    write_note(app, "01 - Knowledge/Antibody-dependent enhancement.md",
               "---\ntype: concept\n---\n# Antibody-dependent enhancement\n\nADE.\n")
    question = next(i for i in app.discovery.list(limit=200) if i["kind"] == "question")
    app.indexer.full_scan()
    app.discovery.refresh()
    assert app.discovery.get(question["id"])["status"] == "new"
    assert all("Antibody-dependent" not in i["title"] for i in app.discovery.list(kind="gap", limit=200))
