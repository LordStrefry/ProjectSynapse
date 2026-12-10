"""Project workspaces: objectives, milestones, tasks, decisions and progress kept in one readable note, and
knowledge shared between projects through each note's own frontmatter instead of copies."""

from pathlib import Path

import pytest

from synapse_os.knowledge.projects import ProjectError, parse_task_text
from synapse_os.vault.markdown import parse_note
from tests.conftest import write_note
from tests.test_assistant import EXTRACTION, QUESTION, no_rate_limit_waits, ollama, research  # noqa: F401

TODAY = "2026-12-10"


def read(app, rel):
    return (Path(app.config.vault.path) / rel).read_text(encoding="utf-8")


def seed(app):
    write_note(app, "01 - Knowledge/Antibody-dependent enhancement.md",
               "---\ntype: concept\ndomain: immunology\n---\n# Antibody-dependent enhancement\n\n"
               "Non-neutralizing antibodies increase uptake of dengue virus.\n\n"
               "## Relationships\n\n- causes:: [[Severe dengue]]\n")
    write_note(app, "01 - Knowledge/Severe dengue.md",
               "---\ntype: concept\n---\n# Severe dengue\n\nPlasma leakage and shock.\n")
    write_note(app, "01 - Knowledge/Biostatistics.md", "---\ntype: concept\n---\n# Biostatistics\n\nStatistics.\n")
    write_note(app, "03 - Sources/Halstead 2014.md",
               "---\ntype: source\ntitle: Halstead 2014\nprojects: ['[[Dengue literature review]]']\n---\n"
               "# Halstead 2014\n\nA review of dengue antibody-dependent enhancement.\n")
    # Written by hand in Obsidian, with the singular "project:" key and its own to-do.
    write_note(app, "07 - Personal/Advisor meeting.md",
               "---\nproject: Dengue literature review\n---\n# Advisor meeting\n\n"
               "- [ ] Email the search strategy to the librarian 📅 2026-12-01\n")
    app.refresh_index()


def test_parse_task_text_reads_obsidian_tasks_fields():
    meta = parse_task_text("Screen abstracts ⏫ 📅 2027-01-10 🆔 scr1 ⛔ srch, prot ✅ 2027-01-09 ^t-1")
    assert meta["text"] == "Screen abstracts"
    assert (meta["due"], meta["done_on"], meta["priority"], meta["id"]) == ("2027-01-10", "2027-01-09", "high", "scr1")
    assert meta["depends_on"] == ["srch", "prot"]
    assert parse_task_text("Weekly sync 🔁 every week 📅 2027-01-02")["recurs"] == "every week"
    assert parse_task_text("Plain [due:: 2027-02-01]")["due"] == "2027-02-01"


def test_project_workspace_lives_in_one_readable_note(app):
    seed(app)
    projects = app.projects
    d = projects.create("Dengue literature review", overview="A systematic review of ADE in secondary dengue.",
                        objectives=["Map the evidence on ADE", "Write the review"], target="2027-06-30")
    rel = d["path"]
    assert rel.startswith("05 - Projects/") and d["status"] == "active" and d["target"] == "2027-06-30"
    text = read(app, rel)
    for heading in ("## Overview", "## Objectives", "## Milestones", "## Tasks", "## Decisions", "## Open Questions",
                    "## Progress Log"):
        assert heading in text
    assert "- [ ] Map the evidence on ADE" in text and "· Project created" in text
    with pytest.raises(ProjectError):
        projects.create("Dengue literature review")
    with pytest.raises(ProjectError):
        projects.add_task(d["id"], "Bad date", due="2027-02-30")
    with pytest.raises(ProjectError):
        projects.add_task(d["id"], "   ")
    with pytest.raises(LookupError):
        projects.dashboard("No such project")

    pid = d["id"]
    projects.add_milestone(pid, "Search strategy agreed", due="2027-01-15")
    projects.add_milestone(pid, "Protocol registered", due="2027-02-01")
    projects.add_task(pid, "Run the PubMed search 🆔 srch", due="2026-12-05", priority="high")
    projects.add_task(pid, "Screen abstracts ⛔ srch")
    projects.add_decision(pid, "Use a random-effects model", rationale="heterogeneity between studies is expected",
                          today=TODAY)
    projects.log_progress(pid, "Met the librarian about search terms", today=TODAY)
    q = projects.add_question(pid, "Does maternal antibody cause ADE in infants?")
    assert q["created"] and q["block_id"]
    assert projects.attach(pid, "Antibody-dependent enhancement")["changed"] is True
    assert projects.attach(pid, "Antibody-dependent enhancement")["changed"] is False  # no duplicates
    projects.add_dependency(pid, "Biostatistics")

    ade = read(app, "01 - Knowledge/Antibody-dependent enhancement.md")
    assert "projects:" in ade and "[[Dengue literature review]]" in ade
    assert ade.endswith("Non-neutralizing antibodies increase uptake of dengue virus.\n\n"
                        "## Relationships\n\n- causes:: [[Severe dengue]]\n")  # the body is untouched

    d = projects.dashboard(pid, today=TODAY)
    assert [o["text"] for o in d["objectives"]] == ["Map the evidence on ADE", "Write the review"]
    assert [m["text"] for m in d["milestones"]] == ["Search strategy agreed", "Protocol registered"]
    assert d["progress"]["milestones"]["next"] == {"text": "Search strategy agreed", "due": "2027-01-15",
                                                   "overdue": False}
    tasks = {t["text"]: t for t in d["tasks"]}
    assert set(tasks) == {"Run the PubMed search", "Screen abstracts", "Email the search strategy to the librarian"}
    assert tasks["Run the PubMed search"]["overdue"] and tasks["Run the PubMed search"]["priority"] == "high"
    assert tasks["Email the search strategy to the librarian"]["note_title"] == "Advisor meeting"  # attached by hand
    assert tasks["Screen abstracts"]["blocked"]
    assert tasks["Screen abstracts"]["blocked_by"][0]["text"] == "Run the PubMed search"
    assert d["progress"]["tasks"] == {"done": 0, "total": 3, "open": 3, "overdue": 2, "due_soon": 0, "blocked": 1}
    assert d["decisions"][0]["date"] == TODAY
    assert d["decisions"][0]["title"] == "Use a random-effects model"
    assert d["decisions"][0]["rationale"] == "heterogeneity between studies is expected"
    assert [e["text"] for e in d["progress_log"]] == ["Project created", "Met the librarian about search terms"]
    assert [x["text"] for x in d["questions"]] == ["Does maternal antibody cause ADE in infants?"]
    assert d["overview"] == "A systematic review of ADE in secondary dengue."
    knowledge = {k["title"]: k for k in d["knowledge"]}
    assert knowledge["Antibody-dependent enhancement"]["attached"]
    assert "linked" in knowledge["Biostatistics"]["via"]
    assert [x["title"] for x in d["documents"]] == ["Halstead 2014"]
    assert d["dependencies"]["requires"][0]["title"] == "Biostatistics"
    assert d["dependencies"]["requires"][0]["mastery"] == "none"  # no quiz or self-assessment yet
    assert d["days_left"] == 202

    # Ticking the milestone writes the Obsidian Tasks done date and a progress entry.
    milestone = next(m for m in d["milestones"] if m["text"] == "Search strategy agreed")
    out = projects.set_task_done(milestone["id"], True, today="2027-01-14")
    assert out["changed"]
    text = read(app, rel)
    assert "- [x] Search strategy agreed 📅 2027-01-15 ✅ 2027-01-14" in text
    assert "· Milestone reached: Search strategy agreed" in text
    d = projects.dashboard(pid, today="2027-01-14")
    assert d["progress"]["milestones"]["done"] == 1 and d["progress"]["percent"] == 50
    assert d["activity"][0] == {"date": "2027-01-14", "kind": "milestone", "text": "Search strategy agreed"}
    search_task = next(t for t in d["tasks"] if t["text"] == "Run the PubMed search")
    projects.set_task_done(search_task["id"], True, today="2027-01-14")
    d = projects.dashboard(pid, today="2027-01-14")
    assert not next(t for t in d["tasks"] if t["text"] == "Screen abstracts")["blocked"]
    projects.set_task_done(search_task["id"], False)
    assert "- [ ] Run the PubMed search 🆔 srch ⏫ 📅 2026-12-05\n" in read(app, rel)
    assert "✅" not in [ln for ln in read(app, rel).splitlines() if "PubMed" in ln][0]

    # A task the user typed in Obsidian shows up after the file is re-read: the vault is the source of truth.
    write_note(app, rel, read(app, rel).replace("## Decisions", "- [ ] Typed in Obsidian 📅 2027-03-01\n\n## Decisions"))
    app.refresh_index()
    assert "Typed in Obsidian" in {t["text"] for t in projects.dashboard(pid)["tasks"]}

    # A stale task id is refused rather than ticking the wrong line.
    edited = read(app, rel).replace("Screen abstracts", "Screen titles and abstracts")
    stale = next(t for t in projects.dashboard(pid)["tasks"] if t["text"] == "Screen abstracts")
    write_note(app, rel, edited)
    with pytest.raises(LookupError):
        projects.set_task_done(stale["id"])

    st = projects.set_status(pid, "completed", note="submitted")
    assert st["previous"] == "active"
    fm = parse_note(read(app, rel), rel).frontmatter
    assert fm["project_status"] == "completed" and fm["finished"]
    listed = {p["title"]: p for p in projects.list()}
    assert listed["Dengue literature review"]["status"] == "completed"
    assert listed["Dengue literature review"]["notes"] == 3  # ADE, Halstead 2014, Advisor meeting
    assert projects.list(include_closed=False) == []
    with pytest.raises(ProjectError):
        projects.set_status(pid, "finished")


def test_knowledge_is_shared_between_projects_not_copied(app):
    seed(app)
    p = app.projects
    review = p.create("Dengue literature review", overview="Antibody-dependent enhancement in dengue.")["id"]
    vaccine = p.create("Vaccine seminar", overview="Dengue vaccines and enhancement.")["id"]
    p.attach(review, "Antibody-dependent enhancement")
    p.attach(vaccine, "Antibody-dependent enhancement")
    write_note(app, "01 - Knowledge/Seminar notes.md",
               "---\ntype: note\nprojects: ['[[Vaccine seminar]]']\n---\n# Seminar notes\n\n"
               "Notes about dengue vaccines and antibody-dependent enhancement risk.\n")
    app.refresh_index()

    files = [f for f in (Path(app.config.vault.path)).rglob("Antibody-dependent enhancement*.md")]
    assert len(files) == 1  # one note, two projects
    fm = parse_note(files[0].read_text(encoding="utf-8"), "x").frontmatter
    assert fm["projects"] == ["[[Dengue literature review]]", "[[Vaccine seminar]]"]

    d = p.dashboard(review)
    assert d["shared_with"][0]["title"] == "Vaccine seminar"
    assert d["shared_with"][0]["examples"] == ["Antibody-dependent enhancement"]
    related = {r["title"]: r for r in p.related_knowledge(review)}
    assert "Severe dengue" in related
    assert any("causes" in reason for reason in related["Severe dengue"]["reasons"])
    assert any("Vaccine seminar" in reason for reason in related["Seminar notes"]["reasons"])
    assert "Antibody-dependent enhancement" not in related  # already part of the project

    # Isolation: notes that belong only to an isolated project stay out of other contexts.
    p.update(vaccine, sharing="isolated")
    seminar = app.notes.find_by_name("Seminar notes")["id"]
    ade = app.notes.find_by_name("Antibody-dependent enhancement")["id"]
    hidden, _ = p.hidden_scope(review)
    assert seminar in hidden and vaccine in hidden and ade not in hidden  # ADE is shared through the open review
    assert p.hidden_scope(vaccine) == (set(), set())
    assert seminar in p.hidden_scope(None)[0]
    assert "Seminar notes" not in {r["title"] for r in p.related_knowledge(review)}
    bundle = app.search.retrieve("dengue vaccines antibody-dependent enhancement", project=review,
                                 hidden_ids=hidden)
    titles = [n["title"] for n in bundle["notes"]]
    assert "Seminar notes" not in titles
    assert titles[0] in ("Antibody-dependent enhancement", "Dengue literature review")
    ade_hit = next(n for n in bundle["notes"] if n["title"] == "Antibody-dependent enhancement")
    assert {"kind": "project", "detail": "part of this project"} in ade_hit["reasons"]
    # Outside the isolated project, its notes are still there for the user to find.
    assert "Seminar notes" in {r["title"] for r in app.search.search("seminar notes vaccines")["results"]}

    assert p.detach(review, "Antibody-dependent enhancement")["changed"]
    fm = parse_note(files[0].read_text(encoding="utf-8"), "x").frontmatter
    assert fm["projects"] == ["[[Vaccine seminar]]"]


@pytest.mark.usefixtures("research", "ollama")
def test_questions_asked_in_a_project_stay_with_it(app):
    pid = app.projects.create("Dengue literature review", objectives=["Explain ADE"])["id"]
    app.projects.add_decision(pid, "Focus on secondary infections", today=TODAY)
    res = app.assistant.ask(QUESTION, project="Dengue literature review")
    assert res["project"] == {"id": pid, "title": "Dengue literature review"}
    cid = res["conversation"]["id"]
    assert res["conversation"]["project_id"] == pid
    assert any(n["id"] == pid for n in res["notes_used"])
    # The project travels into the vault: the conversation note and the concepts it created carry it.
    conv_note = app.notes.get_row(res["conversation"]["note_id"])
    assert parse_note(read(app, conv_note["path"]), "x").frontmatter["projects"] == ["[[Dengue literature review]]"]
    created = [c for c in res["knowledge"]["concepts"] if c.get("created")]
    assert created
    for concept in created:
        fm = parse_note(read(app, concept["path"]), "x").frontmatter
        assert fm["projects"] == ["[[Dengue literature review]]"]
    d = app.projects.dashboard(pid)
    assert [c["id"] for c in d["conversations"]] == [cid]
    assert {c["title"] for c in created} <= {k["title"] for k in d["knowledge"]}

    # A follow-up stays in the project without naming it again.
    follow = app.assistant.ask("And how does that relate to vaccines?", conversation_id=cid, research=False)
    assert follow["project"]["id"] == pid
    unknown = app.assistant.ask("What is dengue?", project="No such project", research=False)
    assert unknown["project"] is None
    assert any("no project called" in w.lower() for w in unknown["warnings"])
    assert EXTRACTION["concepts"][0]["name"]  # the fake model's extraction was used


@pytest.fixture()
def api(app, tmp_path):
    from fastapi.testclient import TestClient

    from synapse_os.server.app import create_app
    from tests.test_server import BASE

    return TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)


def test_projects_over_the_api(app, api):
    from tests.test_server import CSRF, pair

    seed(app)
    writer = pair(api, scopes=["read", "write"], name="laptop")
    reader = pair(api, scopes=["read"], name="phone")
    r = api.post("/api/projects", json={"title": "Dengue literature review", "objectives": ["Map ADE evidence"],
                                        "target": "2027-06-30"}, headers={**writer, **CSRF})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert api.post("/api/projects", json={"title": "Phone project"}, headers={**reader, **CSRF}).status_code == 403
    assert api.post("/api/projects", json={"title": "Dengue literature review"},
                    headers={**writer, **CSRF}).status_code == 409
    assert api.post(f"/api/projects/{pid}/tasks", json={"text": "Bad", "due": "tomorrow"},
                    headers={**writer, **CSRF}).status_code == 400
    assert api.post(f"/api/projects/{pid}/tasks", json={"text": "Run the search", "due": "2027-01-05"},
                    headers={**writer, **CSRF}).status_code == 200
    assert api.post(f"/api/projects/{pid}/milestones", json={"text": "Protocol registered", "due": "2027-02-01"},
                    headers={**writer, **CSRF}).status_code == 200
    assert api.post(f"/api/projects/{pid}/decisions", json={"decision": "Include preprints", "rationale": "speed"},
                    headers={**writer, **CSRF}).status_code == 200
    assert api.post(f"/api/projects/{pid}/progress", json={"text": "Search run"},
                    headers={**writer, **CSRF}).status_code == 200
    assert api.post(f"/api/projects/{pid}/attach", json={"note": "Antibody-dependent enhancement"},
                    headers={**writer, **CSRF}).json()["changed"] is True
    assert api.post(f"/api/projects/{pid}/attach", json={"note": "Nothing like this"},
                    headers={**writer, **CSRF}).status_code == 404

    d = api.get(f"/api/projects/{pid}", headers=reader).json()
    assert d["title"] == "Dengue literature review" and d["progress"]["tasks"]["total"] == 2
    task = next(t for t in d["tasks"] if t["text"] == "Run the search")
    assert api.post("/api/projects/tasks/done", json={"task": task["id"], "done": True},
                    headers={**reader, **CSRF}).status_code == 403
    done = api.post("/api/projects/tasks/done", json={"task": task["id"], "done": True}, headers={**writer, **CSRF})
    assert done.status_code == 200 and done.json()["changed"]
    assert api.get("/api/projects", headers=reader).json()["projects"][0]["tasks"]["done"] == 1
    agenda = api.get("/api/projects/agenda?days=60", headers=reader).json()["items"]
    assert [i["text"] for i in agenda] == ["Email the search strategy to the librarian", "Protocol registered"]
    assert agenda[0]["overdue"] and agenda[0]["project_title"] == "Dengue literature review"
    related = api.get(f"/api/projects/{pid}/related", headers=reader).json()["items"]
    assert "Severe dengue" in {x["title"] for x in related}
    assert api.patch(f"/api/projects/{pid}", json={"status": "paused"}, headers={**writer, **CSRF}).json()["status"] == "paused"
    assert api.patch(f"/api/projects/{pid}", json={"status": "sleeping"}, headers={**writer, **CSRF}).status_code == 422
    assert api.get("/api/projects/does-not-exist", headers=reader).status_code == 404
