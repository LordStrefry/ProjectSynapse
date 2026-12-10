"""GENESIS: the curriculum files, coverage measured from the vault, and learning plans built on the curricula."""

from collections import deque

import pytest
from fastapi.testclient import TestClient

from synapse_os.genesis import LEVELS, Coverage, curriculum_plan, load_catalog, plan_units, unit_question
from synapse_os.genesis.catalog import LINK_RELS, Catalog, Concept, Discipline, Link, Unit
from synapse_os.genesis.coverage import SYNTHESIZED_WORDS
from synapse_os.nocturne import planner
from synapse_os.schema import RELATION_TYPES
from tests.conftest import write_note

# Every discipline and sub-discipline the Phase II brief lists must select curriculum units.
BRIEF_TOPICS = """algebra, calculus, linear algebra, differential equations, probability, statistics, biostatistics,
computational mathematics, general biology, cell biology, molecular biology, genetics, genomics, evolution,
microbiology, immunology, virology, physiology, developmental biology, general chemistry, organic chemistry,
inorganic chemistry, analytical chemistry, physical chemistry, biochemistry, pharmacology, medicinal chemistry,
classical mechanics, thermodynamics, electromagnetism, fluid dynamics, optics, quantum mechanics, relativity,
nuclear physics, astrophysics, infectious disease epidemiology, chronic disease epidemiology, disease transmission,
outbreak investigation, surveillance, causal inference, epidemiological modeling, vaccinology, environmental health,
global health, metallurgy, crystallography, material properties, polymers, ceramics, composites, nanotechnology,
corrosion, semiconductor materials, biomaterials, earth science, environmental science, astronomy, astrobiology,
computer science, artificial intelligence, energy science, engineering"""

EXPLAINED = "This note explains the idea in my own words, with an example. " * 12  # 120 words
assert len(EXPLAINED.split()) >= SYNTHESIZED_WORDS


def concept_note(app, title: str, body: str = EXPLAINED, *, aliases=(), extra: str = "", note_type: str = "concept"):
    alias_line = f"aliases: [{', '.join(aliases)}]\n" if aliases else ""
    write_note(app, f"01 - Knowledge/{title}.md",
               f"---\ntype: {note_type}\ntitle: {title}\n{alias_line}---\n# {title}\n\n{body}\n{extra}")


# ---------------------------------------------------------------------------------------------- the curricula
def test_the_curricula_load_without_problems_and_cover_the_brief():
    cat = load_catalog()
    assert cat.problems() == []
    assert len(cat.disciplines) >= 10 and len(cat.units) >= 100
    for d in cat.disciplines.values():
        assert {u.level for u in d.units} == set(LEVELS), f"{d.id} must teach all five levels"
        assert d.references and all("url" not in r for r in d.references), "references carry no links"
    missing = [t.strip() for t in BRIEF_TOPICS.replace("\n", " ").split(",") if not cat.scope(t.strip())]
    assert missing == []
    # research-level units record open questions, so "open scientific question" is never invented on the fly
    research = [u for u in cat.units.values() if u.level == "research"]
    assert research and all(u.open for u in research)


def test_curriculum_links_are_never_causal_and_include_the_cross_disciplinary_chain():
    cat = load_catalog()
    for link in cat.links:
        assert link.rel in LINK_RELS
        assert RELATION_TYPES[link.rel].category not in ("causal", "mechanistic"), link
    # Quantum mechanics → … → Infectious disease epidemiology, as a path of curriculum links
    graph: dict[str, set[str]] = {}
    for link in cat.links:
        graph.setdefault(link.src.casefold(), set()).add(link.dst.casefold())
    start, goal = "quantum mechanics", "infectious disease epidemiology"
    seen, queue = {start}, deque([start])
    while queue:
        node = queue.popleft()
        for nxt in graph.get(node, ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    assert goal in seen
    for name in ("Enzyme kinetics", "Metabolism", "Protein structure"):
        assert name.casefold() in seen


def test_problems_are_reported_for_inconsistent_curricula():
    def unit(uid, level, requires=(), concepts=("Thing",)):
        return Unit(id=uid, title=uid, level=level, area="Area", discipline="d",
                    concepts=[Concept.parse(c) for c in concepts], requires=list(requires))

    units = [unit("d.a", "introductory", requires=["d.b"]), unit("d.b", "undergraduate", requires=["d.a"]),
             unit("d.c", "expert", requires=["d.missing"], concepts=())]
    cat = Catalog([Discipline("d", "D", "", [], [], [], units)],
                  [Link("Thing", "causes", "Nothing at all", "")])
    problems = "\n".join(cat.problems())
    assert "prerequisite cycle" in problems
    assert "requires unknown unit d.missing" in problems
    assert "unknown level 'expert'" in problems and "d.c: no concepts" in problems
    assert "no unit at level(s) advanced-undergraduate, graduate, research" in problems
    assert "relation 'causes' is not allowed" in problems and "no curriculum concept named 'Nothing at all'" in problems


def test_scope_picks_the_most_specific_match():
    cat = load_catalog()
    label, units = cat.scope("Epidemiology")
    assert label == "Epidemiology and public health" and len(units) == len(cat.disciplines["epidemiology"].units)
    assert cat.scope("public health")[1] == units
    assert cat.scope("biochemistry") == ("Biochemistry", ["chem.biochemistry"])
    assert cat.scope("disease transmission") == ("Disease transmission", ["epi.transmission"])
    astro = cat.scope("astronomy")[1]
    assert astro and all(u.startswith("astro.") for u in astro), "astronomy is a track, not astrobiology too"
    assert all(u.startswith(("astrobio.", "astro.research")) for u in cat.scope("astrobiology")[1])
    assert cat.scope("the study of immunology")[0] == "Immunology"
    assert cat.scope("SIR model") == ("SIR model", ["epi.modeling"])
    assert cat.scope("polymer")[1] == ["mat.polymers"], "a singular finds the plural area"
    assert cat.scope("dengue") is None and cat.scope("") is None and cat.scope("research") is None


def test_order_puts_prerequisites_first():
    cat = load_catalog()
    wanted = ["chem.biochemistry", "chem.organic", "bio.cell", "chem.bonding", "bio.foundations"]
    ordered = cat.order(wanted)
    assert sorted(ordered) == sorted(wanted)
    for uid in ordered:
        for pre in cat.units[uid].requires:
            if pre in wanted:
                assert ordered.index(pre) < ordered.index(uid), (pre, uid)
    assert "chem.organic" in cat.prerequisites("chem.biochemistry", depth=1)


def test_concept_names_and_aliases():
    c = Concept.parse("Function (mathematics)|Function")
    assert c.name == "Function (mathematics)" and c.aliases == ("Function",) and c.label == "Function"
    assert "function" in c.keys and "function (mathematics)" in c.keys
    assert Concept.parse("SIR model").label == "SIR model"
    q = unit_question(load_catalog().units["math.algebra"])
    assert q["mode"] == "quick" and q["unit"] == "math.algebra" and q["queries"] == ["Function", "Linear equation",
                                                                                     "Quadratic equation"]
    assert q["question"].startswith("Algebra and functions: what are Function, Linear equation")


# ---------------------------------------------------------------------------------------------- coverage
def test_coverage_measures_each_state_from_the_vault(app):
    concept_note(app, "Incidence", extra="""
Related: [[Prevalence]]

## Claims
- Incidence counts new cases in a population at risk over a period of time. [status:: user-verified] ^c-inc
""")
    concept_note(app, "Prevalence", "Prevalence counts existing cases.", extra="""
## Claims
- Prevalence is roughly incidence multiplied by the average duration of disease. [status:: unverified] ^c-prev
""")
    concept_note(app, "Mortality", aliases=["Mortality rate"])
    concept_note(app, "Epidemic curves")
    write_note(app, "03 - Sources/Epidemiology.md", "---\ntype: source\ntitle: Epidemiology\n---\n# Epidemiology\n")
    app.refresh_index()

    cat = load_catalog()
    cov = Coverage(app, cat)
    unit = cov.unit(cat.units["epi.foundations"])
    by_name = {c["name"]: c for c in unit["concepts"]}
    inc, prev = by_name["Incidence"], by_name["Prevalence"]
    assert inc["acquired"] and inc["indexed"] and inc["synthesized"] and inc["verified"] and inc["connected"]
    assert not inc["review"]
    assert prev["acquired"] and not prev["synthesized"] and not prev["verified"]
    assert prev["connected"], "a link from another note counts"
    assert prev["review"], "an unchecked claim is awaiting review"
    assert by_name["Mortality rate"]["acquired"], "an alias in the vault matches the concept"
    assert by_name["Epidemic curve"]["acquired"], "a plural title matches"
    assert not by_name["Epidemiology"]["acquired"], "a source note is not a concept note"
    assert unit["totals"]["acquired"] == 4 and unit["totals"]["synthesized"] == 3 and unit["totals"]["verified"] == 1
    assert not unit["covered"], "three of seven concepts explained is not enough"

    # a contradiction found under the verified claim means the concept no longer counts as verified
    concept_note(app, "Incidence", extra="""
## Claims
- Incidence counts new cases in a population at risk over a period of time. [status:: user-verified] ^c-inc
    - contradicts:: [[Some textbook]] · abstract · “a different definition”
""")
    app.refresh_index()
    again = Coverage(app, cat).unit(cat.units["epi.foundations"])
    assert not {c["name"]: c for c in again["concepts"]}["Incidence"]["verified"]

    summary = Coverage(app, cat).summary()
    assert summary["totals"]["acquired"] >= 4 and "does not measure understanding" in summary["note"]
    epi = next(d for d in summary["disciplines"] if d["id"] == "epidemiology")
    assert epi["by_level"]["introductory"]["acquired"] == 4
    growth = Coverage(app, cat).growth(7)
    assert len(growth) == 7 and growth[-1]["total"] == summary["totals"]["acquired"]


def test_a_concept_taught_in_two_units_counts_once(app):
    cat = load_catalog()
    shared = [name for name, hits in cat.concepts.items() if len({u.discipline for u, _c in hits}) == 1
              and len({u.id for u, _c in hits}) > 1]
    assert shared, "the curricula repeat some concepts across units of one discipline"
    _unit, concept = cat.concepts[shared[0]][0]
    concept_note(app, concept.label)
    app.refresh_index()
    did = cat.concepts[shared[0]][0][0].discipline
    d = Coverage(app, cat).discipline(did)
    in_units = sum(1 for u in d["unit_list"] for c in u["concepts"] if c["acquired"])
    assert in_units >= 2 and d["totals"]["acquired"] == 1


# ---------------------------------------------------------------------------------------------- planning
def test_learning_plans_follow_the_curriculum_and_skip_what_the_vault_covers(app):
    planned = plan_units(app, "epidemiology", "introductory")
    label, units, skipped = planned
    assert label == "Epidemiology and public health"
    assert [u.id for u in units] == ["math.algebra", "epi.foundations"] and skipped == []

    for title in ("Function", "Linear equation", "Quadratic equation", "Exponential function", "Logarithm"):
        concept_note(app, title)
    app.refresh_index()
    label, units, skipped = plan_units(app, "epidemiology", "introductory")
    assert [u.id for u in units] == ["epi.foundations"] and skipped == ["math.algebra"]
    questions = curriculum_plan(app, "epidemiology", "introductory")
    assert [q["unit"] for q in questions] == ["epi.foundations"] and questions[0]["mode"] == "quick"

    # an undergraduate request starts at the lowest level the topic has, foundations first
    units = plan_units(app, "biochemistry", "undergraduate")[1]
    ids = [u.id for u in units]
    assert ids[-1] == "chem.biochemistry" and "chem.organic" in ids and ids.index("chem.organic") < ids.index(
        "chem.biochemistry")
    assert curriculum_plan(app, "dengue vaccines") is None


def test_the_research_planner_uses_the_curriculum(app):
    p = planner.plan(app, "Learn undergraduate-level biochemistry", use_model=False)
    assert p.kind == "learn" and p.method == "curriculum"
    assert p.subquestions[-1]["unit"] == "chem.biochemistry" and all("queries" in q for q in p.subquestions)
    other = planner.plan(app, "Learn about the history of dengue vaccines", use_model=False)
    assert other.method != "curriculum" and other.subquestions


def test_the_planner_says_when_the_curriculum_is_already_covered(app):
    cat = load_catalog()
    for c in cat.units["chem.biochemistry"].concepts:
        concept_note(app, c.label)
    for pre in cat.prerequisites("chem.biochemistry", depth=2):
        for c in cat.units[pre].concepts:
            concept_note(app, c.label)
    app.refresh_index()
    p = planner.plan(app, "Learn undergraduate-level biochemistry", use_model=False)
    assert p.method != "curriculum" and any("already cover the curriculum" in n for n in p.notes)


# ---------------------------------------------------------------------------------------------- learning tasks
def test_learn_queues_one_task_per_request(app):
    out = app.genesis.learn(discipline="chemistry", level="graduate", when="now")
    task = out["task"]
    assert not out["duplicate"] and task["kind"] == "learn" and task["state"] == "queued"
    assert task["request"] == "Learn graduate-level Chemistry" and task["level"] == "graduate"
    assert app.genesis.learn(discipline="chemistry", level="graduate", when="now")["duplicate"]
    unit = app.genesis.learn(unit="bio.immunology")["task"]
    assert unit["request"] == "Learn Immunology" and unit["level"] == "advanced-undergraduate"
    with pytest.raises(LookupError):
        app.genesis.learn(discipline="alchemy")
    with pytest.raises(LookupError):
        app.genesis.learn(unit="bio.nothing")
    with pytest.raises(ValueError):
        app.genesis.learn(discipline="physics", level="expert")


def test_genesis_api(app, tmp_path):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    client = TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE)
    reader = {**pair(client, scopes=["read"]), **CSRF}
    asker = {**pair(client, scopes=["read", "ask"]), **CSRF}
    body = client.get("/api/genesis", headers=reader).json()
    assert len(body["disciplines"]) == len(load_catalog().disciplines) and body["totals"]["concepts"] > 500
    assert body["states"]["synthesized"].startswith("Synthesized") and "mastery" in body["note"]
    one = client.get("/api/genesis/epidemiology", headers=reader).json()
    foundations = next(u for u in one["unit_list"] if u["id"] == "epi.foundations")
    assert foundations["requires_units"] == [{"id": "math.algebra", "title": app.genesis.catalog.units["math.algebra"].title,
                                              "discipline": "mathematics"}], "prerequisites are named, across disciplines"
    assert one["unit_list"][0]["concepts"][0]["acquired"] is False and one["links"]
    assert client.get("/api/genesis/alchemy", headers=reader).status_code == 404
    assert len(client.get("/api/genesis/growth", params={"days": 5}, headers=reader).json()["days"]) == 5

    assert client.post("/api/genesis/learn", json={"discipline": "physics"}, headers=reader).status_code == 403
    res = client.post("/api/genesis/learn", json={"discipline": "physics", "level": "introductory"}, headers=asker)
    assert res.status_code == 200 and res.json()["task"]["kind"] == "learn"
    assert res.json()["task"]["request"] == "Learn introductory-level Physics"
    assert client.post("/api/genesis/learn", json={"discipline": "physics", "level": "expert"},
                       headers=asker).status_code == 400
    assert client.post("/api/genesis/learn", json={"unit": "phys.nothing"}, headers=asker).status_code == 404


def test_genesis_cli(app, monkeypatch, capsys):
    from synapse_os import cli
    from synapse_os.cli import main

    monkeypatch.setattr(cli, "_app", lambda args: app)
    monkeypatch.setattr(app, "shutdown", lambda: None)
    assert main(["genesis", "check"]) == 0
    assert "no problems" in capsys.readouterr().out
    assert main(["genesis", "plan", "immunology", "--level", "graduate"]) == 0
    assert "Immunology" in capsys.readouterr().out
    assert main(["genesis", "plan", "dengue"]) == 1
    assert main(["genesis", "show", "materials"]) == 0
    assert "Metals, alloys and phase diagrams" in capsys.readouterr().out
    assert main(["genesis", "learn", "bio.immunology", "--when", "now"]) == 0
    assert "Queued:" in capsys.readouterr().out
