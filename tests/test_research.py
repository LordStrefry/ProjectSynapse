import httpx
import pytest

from synapse_os.research import ResearchEngine, needs_external, plan_queries
from synapse_os.research import http as rhttp
from synapse_os.research.evidence import assess
from synapse_os.research.models import SourceRecord
from tests.research_fixtures import ADE_DOI, ADE_TITLE, Router


@pytest.fixture(autouse=True)
def no_rate_limit_waits(monkeypatch):
    monkeypatch.setattr(rhttp, "HOST_INTERVALS", {})
    monkeypatch.setattr(rhttp, "DEFAULT_INTERVAL", 0.0)


@pytest.fixture()
def engine(app):
    router = Router()
    eng = ResearchEngine(app, transport=httpx.MockTransport(router))
    eng.router = router
    return eng


def test_search_merges_classifies_and_flags(app, engine):
    res = engine.search("What makes antibody-dependent enhancement dangerous in dengue?", "standard")
    assert not res.offline and not res.errors
    ade = [r for r in res.records if r.doi == ADE_DOI]
    assert len(ade) == 1, "the same work from four providers must be merged"
    rec = ade[0]
    assert set(rec.providers) >= {"europepmc", "pubmed", "openalex", "semanticscholar"}
    assert rec.study_design == "rct" and "publication type" in rec.design_basis
    assert rec.pmid == "99000001" and rec.pmcid == "PMC9900001"
    assert res.selected[0].doi == ADE_DOI
    pre = next(r for r in res.records if r.doi == "10.5555/test.pre.0002")
    assert pre.kind == "preprint" and pre.peer_reviewed is False
    retracted = next(r for r in res.records if r.pmid == "99000003")
    assert retracted.retracted and retracted not in res.selected
    hostile = next(r for r in res.records if r.pmid == "99000009")
    assert hostile.injection_flag
    assert any(r.kind == "reference" for r in res.records)
    hosts = {row["destination"] for row in app.db.query("SELECT destination FROM transmissions WHERE channel='research'")}
    assert {"www.ebi.ac.uk", "eutils.ncbi.nlm.nih.gov", "api.openalex.org", "api.semanticscholar.org"} <= hosts


def test_results_are_cached(app, engine):
    engine.search("antibody dependent enhancement dengue", "standard")
    first = len(engine.router.calls)
    engine.search("antibody dependent enhancement dengue", "standard")
    assert len(engine.router.calls) == first


def test_offline_is_reported_not_raised(app):
    eng = ResearchEngine(app, transport=httpx.MockTransport(Router(offline=True)))
    res = eng.search("dengue vaccine", "standard")
    assert res.offline and not res.records
    assert all("offline" in msg for msg in res.errors.values())


def test_api_keys_never_reach_logs_or_cache_keys(app, engine, monkeypatch):
    monkeypatch.setenv("SYNAPSE_SECRET_OPENALEX_API_KEY", "oa-secret-key-123")
    engine.search("dengue serotypes", "standard", sources=["openalex"])
    assert any("api_key=oa-secret-key-123" in c for c in engine.router.calls)  # sent to the service ...
    logged = " ".join(f"{r['destination']} {r['summary']}" for r in app.db.query("SELECT * FROM transmissions"))
    assert "oa-secret-key-123" not in logged  # ... but never logged
    assert not app.db.scalar("SELECT COUNT(*) FROM http_cache WHERE url LIKE '%oa-secret-key%'")


def test_citation_verification(app, engine):
    v = engine.verifier
    assert v.verify("doi", ADE_DOI, ADE_TITLE)["status"] == "verified"
    assert v.verify("doi", ADE_DOI, "A completely different paper about cats")["status"] == "title-mismatch"
    assert v.verify("doi", "10.5555/does.not.exist", "x")["status"] == "not-found"
    assert v.verify("doi", "not-a-doi", "x")["status"] == "malformed"
    assert v.verify("nct", "NCT09900001", "[TEST FIXTURE] Dengue vaccine trial")["status"] == "verified"
    assert v.verify("pmid", "99000001", ADE_TITLE)["status"] == "verified"
    offline = ResearchEngine(app, transport=httpx.MockTransport(Router(offline=True))).verifier
    # A registry answer cached earlier still counts (DOIs do not disappear) ...
    assert offline.verify("doi", ADE_DOI, ADE_TITLE)["status"] == "verified"
    # ... but anything not seen before is reported as unverifiable, never as verified or fabricated.
    assert offline.verify("doi", "10.5555/never.seen", "x")["status"] == "unverifiable"


def test_trial_registry_classification(app, engine):
    res = engine.search("dengue vaccine trial", "deep", sources=["clinicaltrials"])
    trial = res.records[0]
    assert trial.nct == "NCT09900001" and trial.study_design == "rct"


@pytest.mark.parametrize("abstract,expected", [
    ("We followed a prospective cohort of 2,000 children for five years.", "cohort"),
    ("A case-control study of hospitalised patients.", "case-control"),
    ("BALB/c mice were infected and treated.", "animal"),
    ("Patients were enrolled; prior mice experiments motivated this cohort study.", "cohort"),
    ("We built an SEIR transmission model calibrated to surveillance data.", "modeling"),
    ("A cross-sectional seroprevalence survey in three provinces.", "cross-sectional"),
])
def test_design_keywords(abstract, expected):
    rec = assess(SourceRecord(title="Study", provider="test", abstract=abstract))
    assert rec.study_design == expected and rec.design_basis == "keywords in title/abstract"


@pytest.mark.parametrize("title,abstract,types,expected,basis", [
    # A review that describes transmission models is a review, not a modeling study.
    ("Harnessing Wolbachia to Reduce Dengue Transmission - a Review",
     "Wolbachia releases are evaluated with transmission models and field trials.", [], "narrative-review",
     "the title calls it a review"),
    # A review that summarises randomized trials is not itself a randomized trial.
    ("Wolbachia and dengue", "This review summarises randomized controlled trials of Wolbachia releases.", [],
     "narrative-review", "keywords in title/abstract"),
    ("Dengue vaccines: a systematic review and meta-analysis of randomized trials", "", [], "meta-analysis",
     "keywords in title/abstract"),
    ("An umbrella review of dengue vector control", "", [], "systematic-review", "keywords in title/abstract"),
    # "Peer review" in a title does not make the article a review.
    ("Blinding in peer review: a randomized controlled trial", "", [], "rct", "keywords in title/abstract"),
    # MEDLINE's "Observational Study" type covers several designs; the abstract says which.
    ("Risk factors for severe dengue", "A case-control study in two hospitals.", ["Observational Study"],
     "case-control", "publication type 'observational study'; keywords in title/abstract"),
    ("Risk factors for severe dengue", "Data from two hospitals were analysed.", ["Observational Study"],
     "observational", "publication type 'observational study'"),
    # "Review" is a generic article type (OpenAlex, Crossref); the text says when it is a meta-analysis.
    ("Meta-Analysis of Dengue Severity during Infection by Different Dengue Virus Serotypes", "", ["review"],
     "meta-analysis", "publication type 'review'; keywords in title/abstract"),
    # A title that names the animal settles it, even when the abstract mentions patients.
    ("Secondary cross infection with dengue virus serotype 2/3 aggravates vascular leakage in BALB/c mice",
     "Severe dengue in patients is linked to secondary infection; we infected mice sequentially.", [], "animal",
     "keywords in title/abstract"),
])
def test_design_reviews_and_observational_types(title, abstract, types, expected, basis):
    rec = assess(SourceRecord(title=title, provider="test", abstract=abstract, publication_types=types))
    assert (rec.study_design, rec.design_basis) == (expected, basis)
    assert rec.evidence_level == expected


def test_query_planning_and_external_decision():
    q = plan_queries("What makes antibody-dependent enhancement particularly dangerous in dengue virus infections?")
    assert q[0].startswith("antibody-dependent enhancement dangerous dengue")
    assert needs_external("What is new in dengue vaccines this year?", {"notes": [], "claims": []}, "standard")[0]
    strong = {"notes": [{"score": 1.0, "raw_score": 0.9}, {"score": 0.8, "raw_score": 0.7}],
              "claims": [{"status": "source-supported"}] * 3}
    assert not needs_external("How does ADE work?", strong, "standard")[0]
    assert not needs_external("anything", None, "local")[0]
    assert needs_external("How does ADE work?", strong, "deep")[0]


@pytest.mark.parametrize("header", ["15", "Thu, 10 Dec 2026 15:00:15 GMT"])
def test_long_retry_after_is_reported_without_an_early_retry(app, monkeypatch, header):
    from datetime import datetime, timezone

    monkeypatch.setattr(rhttp, "utcnow", lambda: datetime(2026, 12, 10, 15, tzinfo=timezone.utc))
    calls = []

    def limited(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": header})

    client = ResearchEngine(app, transport=httpx.MockTransport(limited)).client
    with pytest.raises(rhttp.SourceHTTPError, match="retry after 15s; skipped this source"):
        client.get("https://registry.example/works")
    assert len(calls) == 1


@pytest.mark.parametrize("limit", [1, 2])
def test_retries_consume_the_outbound_request_budget_and_cache_hits_do_not(app, limit):
    calls = []

    def transient(request):
        calls.append(request)
        return httpx.Response(503, headers={"Retry-After": "0"}) if len(calls) == 1 else httpx.Response(200, json={})

    client = ResearchEngine(app, transport=httpx.MockTransport(transient)).client
    url = "https://registry.example/works"
    with rhttp.request_budget(rhttp.RequestBudget(limit)) as budget:
        if limit == 1:
            with pytest.raises(rhttp.BudgetExhausted):
                client.get(url)
        else:
            assert client.get(url).status == 200
            assert client.get(url).from_cache
    assert len(calls) == budget.used == limit
