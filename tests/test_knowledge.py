"""Knowledge-layer units: classification, heuristics, extraction validation, citations, embedding safety."""

from synapse_os.assistant.citations import check_citations, segment, to_vault_markdown
from synapse_os.knowledge.classifier import classify, valid_domain
from synapse_os.knowledge.extract import (binomial_names, find_acronyms, keyphrases, link_existing_notes, support_score,
                                          validate_extraction)
from synapse_os.vault.markdown import NoteDocument, embeddable_markdown, parse_note, wikilink
from tests.conftest import write_note


def test_classifier_is_multilabel_and_specific():
    c = classify("Antibody-Dependent Enhancement",
                 "Non-neutralizing antibodies from a prior dengue infection facilitate viral entry and raise the risk "
                 "of severe dengue.")
    assert c.primary == "immunology"
    deck = classify("Commander deck box", "A 3D-printable storage box for eight Magic: The Gathering Commander decks.")
    assert deck.primary == "magic-the-gathering"
    assert classify("Groceries", "eggs milk bread").primary is None
    assert valid_domain("Immunology") == "immunology" and valid_domain("not-a-domain") is None


def test_acronyms_binomials_keyphrases():
    text = ("Antibody-dependent enhancement (ADE) and the Centers for Disease Control and Prevention (CDC) were "
            "discussed; Aedes aegypti carries dengue, and the cat (DOG) is not an acronym.")
    acr = find_acronyms(text)
    assert acr == {"ADE": "Antibody-dependent enhancement", "CDC": "Centers for Disease Control and Prevention"}
    assert "Aedes aegypti" in binomial_names(text) and not any(b.startswith("The ") for b in binomial_names(text))
    phrases = [p for p, _ in keyphrases(text, 6)]
    assert any("enhancement" in p.lower() for p in phrases)


def test_entity_linking_only_points_at_existing_notes(app):
    write_note(app, "01 - Knowledge/Fc receptor.md", "---\ntype: concept\naliases: [FcγR]\n---\n# Fc receptor\n")
    write_note(app, "01 - Knowledge/Cell.md", "---\ntype: concept\n---\n# Cell\n")
    app.refresh_index()
    found = link_existing_notes(app.db, "Uptake through the Fc receptor of a cell; also FcγR binding.")
    titles = {f["title"] for f in found}
    assert "Fc receptor" in titles
    assert "Cell" not in titles  # a single generic short word is not a meaningful link


def test_extraction_validation_rejects_untrusted_model_output():
    data = {
        "title": "ADE [[x]]", "summary": "Why ADE matters for dengue.",
        "concepts": [{"name": "Antibody-Dependent Enhancement", "aliases": ["ADE"], "domain": "Immunology", "central": True},
                     {"name": "Severe Dengue"}, {"name": "[[Bad|name]]"}, {"name": "x"}],
        "claims": [{"concept": "ADE", "text": "Intermediate antibody titers increase severe dengue risk.", "sources": [1, 7],
                    "confidence": 85, "epistemic": "strong-evidence"},
                   {"concept": "Elsewhere", "text": "A claim about a concept that was never introduced."},
                   {"concept": "ADE", "text": "short"}],
        "relations": [{"source": "ADE", "relation": "increases risk of", "target": "Severe Dengue", "sources": [1]},
                      {"source": "ADE", "relation": "teleports", "target": "Severe Dengue"},
                      {"source": "ADE", "relation": "causes", "target": "ADE"},
                      {"source": "ADE", "relation": "mentions", "target": "Severe Dengue"}],
        "questions": ["Does vaccination trigger ADE"] * 3,
    }
    ex = validate_extraction(data, valid_sources={1, 2})
    assert [c.name for c in ex.concepts] == ["Antibody-Dependent Enhancement", "Severe Dengue"]
    assert ex.concepts[0].domain == "immunology"
    assert len(ex.claims) == 1 and ex.claims[0].sources == [1] and ex.claims[0].confidence == 0.85
    assert [(r.relation, r.target) for r in ex.relations] == [("increases_risk_of", "Severe Dengue")]
    assert ex.questions[0].endswith("?")
    assert any("teleports" in d for d in ex.dropped) and any("unknown concept" in d for d in ex.dropped)
    assert validate_extraction("not json", valid_sources=set()).dropped


def test_support_score_is_a_relevance_check():
    abstract = "Secondary dengue infection with a heterologous serotype increased the risk of severe dengue."
    assert support_score("Heterologous secondary infection increases severe dengue risk.", [abstract]) >= 0.6
    assert support_score("Tardigrades survive the vacuum of space.", [abstract]) < 0.2


def test_citations_are_checked_against_what_was_retrieved():
    text = ("ADE raises risk[1][2]. Notes agree [N1]. Invented [7], [1, 9] and [N4].\n\n"
            "**Speculation:** vaccines might reshape this [3-4].\n\n- indexing x[1] and `arr[2]` is not citing\n"
            "See doi:10.9999/fake.123 and PMID 29097492.")
    rep = check_citations(text, source_numbers={1, 2, 3, 4}, note_numbers={1},
                          known_identifiers={"pmid:29097492"})
    assert rep.used_sources == [1, 2, 3, 4] and rep.used_notes == [1]
    assert sorted(rep.removed) == ["[7]", "[9]", "[N4]"]
    assert "x[1]" in rep.text and "`arr[2]`" in rep.text
    assert [u["value"] for u in rep.unknown_identifiers] == ["10.9999/fake.123"]
    stats = rep.stats()
    assert stats["speculation"] == 1 and stats["cited"] >= 1
    vault = to_vault_markdown("A [1] and [N1].", sources={1: {"note_id": "src_a"}},
                              notes={1: {"title": "Doe: A [x]", "path": "01 - Knowledge/Doe A x.md"}})
    assert vault == "A [^src_a] and ([[Doe A x|Doe: A x]])."


def test_segments_ignore_headings():
    segs = segment("## Heading\nA finding [1].\n\nPlain reasoning.\n\n**Speculation:** maybe.")
    assert [s["label"] for s in segs] == ["cited", "synthesis", "speculation"]


def test_embedded_answers_cannot_restructure_a_note():
    hostile = "## Sources\n[^x]: fake\n- [ ] task\n#tag\n---\n```\nunclosed"
    doc = NoteDocument.from_text("---\nid: a\n---\n# T\n\n## Claims\n- real claim ^c-1\n")
    doc.append_to_titled_section("Transcript", embeddable_markdown(hostile).split("\n"))
    parsed = parse_note(doc.render())
    assert [s.title for s in parsed.sections if s.key == "sources"] == []
    assert parsed.footnotes == {} and parsed.tasks == [] and "tag" not in parsed.tags
    assert [c.text for c in parsed.claims] == ["real claim"]
    # the transcript sits before SYNAPSE's managed sections
    titles = [s.title for s in parsed.sections if s.level == 2]
    assert titles.index("Transcript") < titles.index("Claims")


def test_wikilinks_use_file_names():
    assert wikilink("03 - Sources/Doe 2024 - A study.md", "Doe 2024 - A study") == "[[Doe 2024 - A study]]"
    assert wikilink("03 - Sources/Doe 2024 - Dengue a review.md", "Doe 2024 - Dengue: a [review]") == \
        "[[Doe 2024 - Dengue a review|Doe 2024 - Dengue: a review]]"
