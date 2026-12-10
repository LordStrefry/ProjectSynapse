"""Live checks against the real public APIs. Run with: SYNAPSE_LIVE_TESTS=1 pytest -m live"""
import os

import pytest

pytestmark = [pytest.mark.live, pytest.mark.skipif(not os.environ.get("SYNAPSE_LIVE_TESTS"), reason="live tests disabled")]

KATZELNICK_DOI = "10.1126/science.aan6836"
KATZELNICK_TITLE = "Antibody-dependent enhancement of severe dengue disease in humans"


@pytest.mark.parametrize("source", ["pubmed", "openalex", "crossref", "arxiv", "clinicaltrials", "europepmc",
                                    "semanticscholar", "wikipedia", "openfda"])
def test_connector_returns_records(app, source):
    from synapse_os.research.http import SourceHTTPError

    query = "ivermectin" if source == "openfda" else "antibody-dependent enhancement dengue"
    try:
        records = app.research.connectors[source].search(query, 3)
    except SourceHTTPError as exc:
        if exc.status in (429, 503):
            pytest.skip(f"{source} is rate-limiting or temporarily unavailable: {exc}")
        raise
    assert records and all(r.title for r in records)


def test_real_citation_verification(app):
    v = app.research.verifier
    assert v.verify("doi", KATZELNICK_DOI, KATZELNICK_TITLE)["status"] == "verified"
    assert v.verify("doi", KATZELNICK_DOI, "Wolbachia blocks dengue transmission")["status"] == "title-mismatch"
    assert v.verify("doi", "10.1126/science.zzz9999999", "Invented")["status"] == "not-found"
    assert v.verify("pmid", "29097492", KATZELNICK_TITLE)["status"] == "verified"
