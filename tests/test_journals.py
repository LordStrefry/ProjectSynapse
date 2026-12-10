"""Watching particular journals: the registry, reading journal names in requests, and monitoring tasks."""

import json
import re
from datetime import timedelta
from urllib.parse import unquote_plus

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse_os.nocturne import handlers as nhandlers
from synapse_os.nocturne import planner
from synapse_os.nocturne.store import TaskError
from synapse_os.research import ResearchEngine
from synapse_os.research import http as rhttp
from synapse_os.research import journals as J
from synapse_os.util import iso, utcnow
from tests.test_nocturne import IDLE

TODAY = utcnow().date()
RECENT = (TODAY - timedelta(days=3)).isoformat()


@pytest.fixture(autouse=True)
def no_rate_limit_waits(monkeypatch):
    monkeypatch.setattr(rhttp, "HOST_INTERVALS", {})
    monkeypatch.setattr(rhttp, "DEFAULT_INTERVAL", 0.0)


@pytest.fixture()
def noc(app):
    svc = app.nocturne
    svc.sensors.read = lambda fresh=False: IDLE
    return svc


def epmc_item(n: int, title: str, *, pub_types=("Journal Article",), journal="N Engl J Med", abstract=True) -> dict:
    return {"id": f"9910{n:04d}", "source": "MED", "pmid": f"9910{n:04d}", "doi": f"10.5555/test.nejm.{n}",
            "title": title, "journalInfo": {"journal": {"title": journal}}, "pubYear": RECENT[:4],
            "firstPublicationDate": RECENT, "pubTypeList": {"pubType": list(pub_types)},
            "abstractText": f"[TEST FIXTURE] Abstract of {title}" if abstract else None, "isOpenAccess": "N"}


def crossref_item(n: int, title: str, abstract: str | None = None) -> dict:
    y, m, d = (int(x) for x in RECENT.split("-"))
    item = {"DOI": f"10.5555/test.prl.{n}", "title": [title], "type": "journal-article",
            "author": [{"given": "Ada", "family": "Test"}], "issued": {"date-parts": [[y, m, d]]},
            "published": {"date-parts": [[y, m, d]]}, "container-title": ["Physical Review Letters"],
            "URL": f"https://doi.org/10.5555/test.prl.{n}"}
    if abstract:
        item["abstract"] = f"<jats:p>{abstract}</jats:p>"
    return item


class Journals:
    """A stand-in for Europe PMC and Crossref that answers journal searches and records them."""

    def __init__(self):
        self.calls: list[str] = []
        self.epmc_status = 200
        self.crossref_status = 200
        self.offline = False
        self.epmc = [epmc_item(1, "[TEST FIXTURE] Antimicrobial resistance in sepsis: a randomized trial",
                               pub_types=("Randomized Controlled Trial", "Journal Article")),
                     epmc_item(2, "[TEST FIXTURE] Antimicrobial resistance surveillance in hospitals")]
        self.crossref = [crossref_item(1, "[TEST FIXTURE] Antimicrobial resistance and bacterial swimming physics",
                                       abstract="Motility under drug pressure."),
                         crossref_item(2, "[TEST FIXTURE] Quantum entanglement in magnon systems")]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = unquote_plus(str(request.url))
        self.calls.append(url)
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        host, path = request.url.host, request.url.path

        def js(obj, status=200):
            return httpx.Response(status, content=json.dumps(obj).encode(), headers={"content-type": "application/json"})

        if host == "www.ebi.ac.uk":
            if self.epmc_status != 200:
                return js({"error": "busy"}, self.epmc_status)
            items = self.epmc if 'ISSN:"0028-4793"' in url else []
            return js({"hitCount": len(items), "resultList": {"result": items}})
        if host == "api.crossref.org" and path.startswith("/journals/"):
            if self.crossref_status != 200:
                return js({"status": "error"}, self.crossref_status)
            issn = path.split("/")[2]
            items = self.crossref if issn in ("1079-7114", "0031-9007") else []
            if issn == "0028-4793":  # NEJM looked up in Crossref when Europe PMC is unavailable
                items = [{**crossref_item(9, "[TEST FIXTURE] Antimicrobial resistance in sepsis: a randomized trial"),
                          "DOI": "10.5555/test.nejm.1", "container-title": ["New England Journal of Medicine"]}]
            return js({"message": {"total-results": len(items), "items": items}})
        return js({"error": "unexpected"}, 404)


@pytest.fixture()
def sources(app):
    fake = Journals()
    app.__dict__["research"] = ResearchEngine(app, transport=httpx.MockTransport(fake))
    return fake


# ---------------------------------------------------------------------------------------------- the registry
def issn_ok(issn: str) -> bool:
    """The ISSN check digit (ISO 3297): weights 8..2 on the first seven digits, modulo 11."""
    digits = issn.replace("-", "")
    total = sum(int(d) * w for d, w in zip(digits[:7], range(8, 1, -1)))
    check = (11 - total % 11) % 11
    return digits[7] == ("X" if check == 10 else str(check))


def test_the_journal_list_is_consistent():
    ids = [j.id for j in J.JOURNALS]
    assert len(ids) == len(set(ids)) and len(ids) >= 20
    shorts = [j.short for j in J.JOURNALS]
    assert len(shorts) == len(set(shorts)), "each journal has its own short name"
    all_issns = [i for j in J.JOURNALS for i in j.issns]
    assert len(all_issns) == len(set(all_issns))
    for j in J.JOURNALS:
        assert j.group in J.GROUPS and j.index in J.INDEX_LABELS and j.field
        assert j.issns and all(re.fullmatch(r"\d{4}-\d{3}[\dX]", i) and issn_ok(i) for i in j.issns), j.id
        for name in (j.id, j.name, *j.aliases):
            assert J.resolve(name) is j, (name, j.id)
    for name in ("NEJM", "Lancet", "Nature", "Science", "Cell", "JAMA", "PNAS"):  # the journals the brief names
        assert J.resolve(name) is not None, name
    assert J.resolve("N. Engl. J. Med.") is J.BY_ID["nejm"] and J.resolve("the lancet") is J.BY_ID["lancet"]
    assert J.resolve("Journal of Imaginary Results") is None
    with pytest.raises(ValueError, match="does not know"):
        J.require(["nejm", "Journal of Imaginary Results"])


@pytest.mark.parametrize("request_text, topic, names, hint", [
    ("Monitor antimicrobial resistance in NEJM and The Lancet", "antimicrobial resistance", ["NEJM", "The Lancet"],
     False),
    ("Monitor NEJM and JAMA for antimicrobial resistance", "antimicrobial resistance", ["NEJM", "JAMA"], False),
    ("Monitor recent publications on antimicrobial resistance in NEJM, JAMA and the Lancet",
     "antimicrobial resistance", ["NEJM", "JAMA", "The Lancet"], False),
    ("Monitor NEJM for new publications on antimicrobial resistance", "antimicrobial resistance", ["NEJM"], False),
    ("Please keep me updated on long COVID in Nature Medicine", "long COVID", ["Nature Medicine"], False),
    ("Monitor CRISPR in Cell", "CRISPR", ["Cell"], False),
    ("Monitor Nature and Science for CRISPR", "CRISPR", ["Nature", "Science"], False),
    ("Monitor causal inference in AJE, IJE and Epidemiology", "causal inference", ["AJE", "IJE", "Epidemiology"],
     False),
    ("Track antimicrobial resistance published in Clin Infect Dis or J. Infect. Dis.", "antimicrobial resistance",
     ["Clinical Infectious Diseases", "The Journal of Infectious Diseases"], False),
    ("Monitor NEJM", "", ["NEJM"], False),
    ("Monitor the journal Nature", "", ["Nature"], False),
    ("Monitor recent developments in Science", "", ["Science"], False),
    ("Monitor antimicrobial resistance (journals: NEJM, lancet)", "antimicrobial resistance", ["NEJM", "The Lancet"],
     False),
    # ordinary words and field names are not journals unless the sentence makes them one
    ("Monitor research in cell biology", "cell biology", [], False),
    ("Monitor research in Epidemiology", "Epidemiology", [], True),
    ("Monitor dengue in children", "dengue in children", [], False),
    ("Monitor Nature", "Nature", [], True),
    ("Monitor new publications on dengue", "dengue", [], False),
])
def test_journal_names_are_read_from_where_a_sentence_puts_them(request_text, topic, names, hint):
    got_topic, journals, got_hint = planner.monitor_target(request_text)
    assert (got_topic, [j.short for j in journals], bool(got_hint)) == (topic, names, hint)


def test_journal_suffix_round_trip_and_topic_matching():
    request = J.with_journals("Monitor dengue", [J.BY_ID["nejm"], J.BY_ID["lancet"]])
    assert request == "Monitor dengue (journals: NEJM, The Lancet)"
    assert J.take_suffix(request) == ("Monitor dengue", ["NEJM", "The Lancet"])
    assert J.with_journals(request, []) == "Monitor dengue"
    with pytest.raises(ValueError):
        planner.monitor_target("Monitor dengue (journals: Journal of Imaginary Results)")
    assert J.matches_topic("Antimicrobial-resistance trends", None, "antimicrobial resistance")
    assert J.matches_topic("Resistance to antimicrobials", None, "antimicrobial resistance"), "any order, plurals"
    assert not J.matches_topic("Bacterial resistance to heat", None, "antimicrobial resistance"), "every word"
    assert J.matches_topic("Gaussian entanglement", "Quantum states of light.", "quantum entanglement"), \
        "the abstract counts"
    assert not J.matches_topic("Gaussian entanglement", None, "quantum entanglement")
    assert J.matches_topic("Dengue vaccines in infants", "", "dengue vaccine"), "a plural ending is allowed"
    assert J.matches_topic("Base editing in embryos: off-target effects of CRISPR", None,
                           "CRISPR base editing off-target effects"), "a long topic needs all its words, in any order"
    assert J.matches_topic("Anything at all", None, "recent research"), "no topic words: everything matches"


# ---------------------------------------------------------------------------------------------- searching
def test_journal_searches_filter_by_issn_and_date(app, sources):
    epmc = app.research.connectors["europepmc"]
    since = (TODAY - timedelta(days=20)).isoformat()
    recs = epmc.search_recent("antimicrobial resistance", since, issns=J.BY_ID["nejm"].issns)
    q = sources.calls[-1]
    assert 'TITLE_ABS:"antimicrobial resistance"' in q and '(ISSN:"0028-4793" OR ISSN:"1533-4406")' in q
    assert f"FIRST_PDATE:[{since} TO {TODAY.isoformat()}]" in q and len(recs) == 2
    epmc.search_recent("", since, issns=J.BY_ID["nejm"].issns)
    assert "TITLE_ABS" not in sources.calls[-1], "no topic: every new record in the journal"
    xref = app.research.connectors["crossref"]
    recs = xref.search_recent("antimicrobial resistance", since, issn="1079-7114")
    q = sources.calls[-1]
    assert "/journals/1079-7114/works" in q and f"from-pub-date:{since}" in q and "type:journal-article" in q
    assert "query.bibliographic=antimicrobial resistance" in q and "select=" in q
    assert [r.title for r in recs] == ["[TEST FIXTURE] Antimicrobial resistance and bacterial swimming physics"], \
        "Crossref matches loosely, so off-topic records are dropped"
    assert recs[0].abstract == "Motility under drug pressure."
    assert len(xref.search_recent("", since, issn="1079-7114")) == 2
    with pytest.raises(ValueError):
        xref.search_recent("x", since, issn="not-an-issn")


def run_monitor(noc, request: str):
    task = noc.submit(request)["task"]
    noc.run_pending()
    return noc.store.require(task["id"])


def report_of(app, task) -> str:
    return (app.fs.root / app.notes.get_row(task["note_id"])["path"]).read_text(encoding="utf-8")


def test_monitoring_journals_uses_each_journals_index(app, noc, sources):
    t = run_monitor(noc, "Monitor antimicrobial resistance in NEJM and Physical Review Letters")
    assert t["kind"] == "monitor" and t["state"] == "monitoring", t["message"]
    epmc = [c for c in sources.calls if "ebi.ac.uk" in c]
    xref = [c for c in sources.calls if "crossref" in c]
    assert len(epmc) == 1 and 'ISSN:"0028-4793"' in epmc[0] and "1079-7114" not in epmc[0]
    assert len(xref) == 1 and "/journals/0031-9007/works" in xref[0], "PRL's new records come from Crossref"
    titles = {r["title"] for r in app.db.query("SELECT title FROM notes WHERE type = 'source'")}
    assert len(titles) == 3 and not any("Quantum" in x for x in titles)
    flagged = app.db.query("SELECT title, detail FROM review_items WHERE kind = 'emerging-development'")
    assert len(flagged) == 1 and "randomized trial" in flagged[0]["title"].lower()
    assert "N Engl J Med" in flagged[0]["detail"]
    report = report_of(app, t)
    assert "### Journals watched" in report and "NEJM: searched in Europe PMC" in report
    assert "PRL: searched in Crossref" in report and "has not been read in full" in report
    assert "### New publications in the last run (3)" in report
    state = t["checkpoint"]["monitor"]
    assert set(state["journal_since"]) == {"nejm", "physical-review-letters"}

    # The next run searches again from two weeks before this one (indexes add records late); nothing is added twice.
    sources.calls.clear()
    noc.store.update(t["id"], scheduled_for=iso())
    noc.run_pending()
    lookback = (TODAY - timedelta(days=nhandlers.MonitorHandler.LOOKBACK_DAYS)).isoformat()
    assert any(f"FIRST_PDATE:[{lookback} TO" in c for c in sources.calls)
    assert any(f"from-pub-date:{lookback}" in c for c in sources.calls)
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == 3
    assert app.db.scalar("SELECT COUNT(*) FROM review_items WHERE kind = 'emerging-development'") == 1


def test_a_journal_europe_pmc_cannot_answer_for_is_looked_up_in_crossref(app, noc, sources):
    sources.epmc_status = 503
    t = run_monitor(noc, "Monitor antimicrobial resistance in NEJM")
    assert t["state"] == "monitoring", t["message"]
    assert any("/journals/0028-4793/works" in c for c in sources.calls)
    report = report_of(app, t)
    assert "NEJM: searched in Crossref" in report and "Europe PMC answered with error 503" in report
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == 1


def test_monitoring_waits_when_no_index_can_be_reached(app, noc, sources):
    sources.offline = True
    t = run_monitor(noc, "Monitor antimicrobial resistance in NEJM and PRL")
    assert t["state"] == "queued" and "no journal index could be reached" in t["message"]
    assert t["next_attempt"] > iso()
    sources.offline = False
    sources.epmc_status = sources.crossref_status = 404
    noc.store.update(t["id"], next_attempt=iso())
    noc.run_pending()
    t = noc.store.require(t["id"])
    assert t["state"] in ("failed", "queued") and "refused" in (t["last_error"] or t["message"] or "")


def test_more_new_records_than_a_run_adds_are_listed_not_added(app, noc, sources, monkeypatch):
    monkeypatch.setattr(nhandlers.MonitorHandler, "MAX_NEW", 1)
    sources.epmc = [epmc_item(n, f"[TEST FIXTURE] Antimicrobial resistance report {n}") for n in range(1, 5)]
    t = run_monitor(noc, "Monitor antimicrobial resistance in NEJM")
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE type = 'source'") == 1
    report = report_of(app, t)
    assert "### Found but not added (3)" in report and "(<https://doi.org/10.5555/test.nejm." in report
    assert "looked at again next run" in t["message"] or any(
        "more new publication" in (e["message"] or "") for e in noc.store.events(t["id"]))
    assert len(t["checkpoint"]["monitor"]["seen"]) == 1, "the ones not added are looked at again next run"


def test_submitting_journal_tasks(app, noc):
    out = noc.submit("Antimicrobial resistance", journals=["nejm", "The Lancet"])
    assert out["task"]["kind"] == "monitor" and out["task"]["recurrence"] == "weekly"
    assert out["task"]["request"] == "Antimicrobial resistance (journals: NEJM, The Lancet)"
    same = noc.submit("Antimicrobial resistance", journals=["nejm", "lancet"])
    assert same["duplicate"]
    again = noc.submit("Antimicrobial resistance", journals=["lancet", "nejm"])
    assert again["duplicate"], "the same journals in another order are the same task"
    other = noc.submit("Antimicrobial resistance", journals=["jama"])
    assert not other["duplicate"]
    named = noc.submit("Monitor dengue in NEJM", journals=["nejm", "jama"])["task"]
    assert named["request"] == "Monitor dengue in NEJM (journals: JAMA)", "a journal already named is not repeated"
    for bad, kw in [("Dengue", {"journals": ["Journal of Imaginary Results"]}),
                    ("What causes dengue?", {"journals": ["nejm"]}),
                    ("Learn virology", {"kind": "learn", "journals": ["nejm"]}),
                    ("Dengue", {"journals": [j.id for j in J.JOURNALS[:13]]})]:
        with pytest.raises(TaskError):
            noc.submit(bad, **kw)


def test_journals_api(app):
    from synapse_os.server.app import create_app
    from tests.test_server import BASE, CSRF, pair

    client = TestClient(create_app(app, static_dir=app.paths.home / "no-interface"), base_url=BASE)
    headers = {**pair(client, scopes=["read", "ask"], name="journals"), **CSRF}
    data = client.get("/api/journals", headers=headers).json()
    assert {j["id"] for j in data["journals"]} == set(J.BY_ID) and "read in full" in data["note"]
    nejm = next(j for j in data["journals"] if j["id"] == "nejm")
    assert nejm["index_label"] == "Europe PMC" and nejm["issns"] == ["0028-4793", "1533-4406"]
    r = client.post("/api/tasks", json={"request": "Antimicrobial resistance", "journals": ["nejm"], "when": "tonight"},
                    headers=headers)
    assert r.status_code == 200 and r.json()["task"]["request"].endswith("(journals: NEJM)")
    r = client.post("/api/tasks", json={"request": "Antimicrobial resistance", "journals": ["nope"]}, headers=headers)
    assert r.status_code == 400 and "does not know" in r.json()["error"]
