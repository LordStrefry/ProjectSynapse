import pytest


@pytest.fixture()
def kb(app):
    n = app.notes
    ade = n.create(note_type="concept", title="Antibody-Dependent Enhancement",
                   summary="Non-neutralizing antibodies from a previous dengue infection can enhance viral entry "
                           "into Fc-receptor bearing cells, increasing the risk of severe dengue.",
                   frontmatter={"domain": "immunology", "aliases": ["ADE"], "domains": ["immunology", "virology"]})
    dengue = n.create(note_type="concept", title="Dengue Virus",
                      summary="A mosquito-borne flavivirus with four serotypes transmitted by Aedes mosquitoes.",
                      frontmatter={"domain": "virology"})
    wolb = n.create(note_type="concept", title="Wolbachia",
                    summary="An intracellular bacterium that blocks arbovirus replication in mosquitoes.",
                    frontmatter={"domain": "microbiology", "tags": ["vector-control"]})
    mtg = n.create(note_type="concept", title="Commander Deck Storage",
                   summary="Design notes for a 3D-printed box holding eight Magic: The Gathering decks.",
                   frontmatter={"domain": "magic-the-gathering"})
    secret = n.create(note_type="personal", title="Private Reflection", summary="Dengue research makes me anxious.",
                      privacy="private")
    n.patch(wolb.id, lambda d: (d.add_relation("prevents", "Dengue Virus", status="accepted"), True)[1])
    n.patch(ade.id, lambda d: (d.add_claim("Secondary heterotypic infection increases severe dengue risk.",
                                           status="source-supported"), True)[1])
    app.search.ensure_embeddings(limit=10_000)
    return {"ade": ade, "dengue": dengue, "wolb": wolb, "mtg": mtg, "secret": secret}


def test_keyword_and_explanations(app, kb):
    res = app.search.search("antibody enhancement dengue")
    ids = [r["id"] for r in res["results"]]
    assert ids[0] == kb["ade"].id
    kinds = {r["kind"] for r in res["results"][0]["reasons"]}
    assert "keyword" in kinds and "semantic" in kinds
    assert kb["mtg"].id not in ids[:3]


def test_alias_exact_match(app, kb):
    res = app.search.search("ADE")
    assert res["results"][0]["id"] == kb["ade"].id
    assert any(r["kind"] == "alias" for r in res["results"][0]["reasons"])


def test_graph_expansion_pulls_in_related_notes(app, kb):
    res = app.search.search("Wolbachia arbovirus")
    by_id = {r["id"]: r for r in res["results"]}
    assert kb["dengue"].id in by_id
    graph = [r for r in by_id[kb["dengue"].id]["reasons"] if r["kind"] == "graph"]
    assert graph and graph[0]["rel"] == "prevents"


def test_filters(app, kb):
    res = app.search.search("dengue domain:virology")
    assert {r["id"] for r in res["results"]} <= {kb["ade"].id, kb["dengue"].id}
    res = app.search.search("domain:life-sciences type:concept")
    assert kb["wolb"].id in {r["id"] for r in res["results"]}
    res = app.search.search("#vector-control")
    assert [r["id"] for r in res["results"]] == [kb["wolb"].id]


def test_privacy_ceiling_excludes_private_notes(app, kb):
    everything = {r["id"] for r in app.search.search("dengue")["results"]}
    assert kb["secret"].id in everything
    shareable = {r["id"] for r in app.search.search("dengue", privacy_max="personal")["results"]}
    assert kb["secret"].id not in shareable


@pytest.mark.parametrize("nasty", ['"', 'dengue"', "NEAR(a b)", "a AND OR NOT", "col:*", "*", "(((", "'; DROP TABLE notes; --"])
def test_hostile_queries_do_not_break_search(app, kb, nasty):
    app.search.search(nasty)
    app.search.search_claims(nasty)
    app.search.search_memories(nasty)
    assert app.db.scalar("SELECT COUNT(*) FROM notes") > 0


def test_claims_and_memories(app, kb):
    claims = app.search.search_claims("heterotypic infection severe dengue")
    assert claims and claims[0]["note_id"] == kb["ade"].id and claims[0]["status"] == "source-supported"
    mems = app.search.search_memories("Wolbachia arbovirus")
    assert any(m["note_id"] == kb["wolb"].id for m in mems)


def test_retrieve_bundle_has_passages(app, kb):
    bundle = app.search.retrieve("How does antibody-dependent enhancement worsen dengue?")
    assert bundle["notes"][0]["id"] == kb["ade"].id
    assert bundle["notes"][0]["passages"]


def test_embeddings_follow_edits(app, kb):
    from synapse_os.util import sha256_text
    before = app.search.status()["lexical"]["coverage"]
    assert before["embedded"] == before["total"] > 0
    app.notes.patch(kb["mtg"].id, lambda d: (d.add_claim("Sleeves add 20% to deck thickness.", status="user-asserted"), True)[1])
    assert app.search.ensure_embeddings(limit=10_000) > 0
    removed = app.search.vectors.garbage_collect()
    assert removed >= 0
    assert app.db.scalar("SELECT COUNT(*) FROM embedding_cache WHERE text_hash = ?",
                         (sha256_text("Sleeves add 20% to deck thickness."),)) >= 1
