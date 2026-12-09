from synapse_os.vault.markdown import (
    NoteDocument, parse_inline_fields, parse_note, split_frontmatter, strip_markdown,
)

NOTE = """---
id: knw_test000001
type: concept
title: Antibody-Dependent Enhancement
aliases: [ADE]
domain: immunology
created: 2026-12-09T22:41:00Z
---
# Antibody-Dependent Enhancement

> [!abstract] Summary
> ADE happens when antibodies **enhance** infection.

## Notes
My own thoughts with a [[Dengue Virus|dengue]] link and a #tag/nested tag.

```
[[Not A Link]] inside code
```

## Claims
- Secondary infection raises severe dengue risk.[^src_aaaa] [evidence:: cohort] [status:: source-supported] ^c-abc12345
- A claim without metadata

## Relationships
- associated_with:: [[Severe Dengue]] [confidence:: 0.8] [sources:: src_aaaa]
- is a component of:: [[Dengue Immunopathogenesis]]

## Open Questions
- [ ] Does it happen after vaccination? ^q-1
- [x] Is it serotype dependent? ^q-2

## Sources
[^src_aaaa]: [[Katzelnick 2017 - Antibody-dependent enhancement]]
"""


def test_parse_full_note():
    p = parse_note(NOTE, "01 - Knowledge/Antibody-Dependent Enhancement.md")
    assert p.note_id == "knw_test000001"
    assert p.title == "Antibody-Dependent Enhancement"
    assert p.summary.startswith("ADE happens")
    targets = {w.target for w in p.wikilinks}
    assert "Dengue Virus" in targets and "Not A Link" not in targets
    assert "tag/nested" in p.tags
    assert len(p.claims) == 2
    c = p.claims[0]
    assert c.block_id == "c-abc12345" and c.source_refs == ["src_aaaa"]
    assert c.attrs["evidence"] == "cohort" and c.text == "Secondary infection raises severe dengue risk."
    rels = {(r.rel, r.target) for r in p.relations}
    assert ("associated_with", "Severe Dengue") in rels
    assert ("is_a_component_of", "Dengue Immunopathogenesis") in rels
    assert [q.answered for q in p.questions] == [False, True]
    assert p.footnotes["src_aaaa"].startswith("[[Katzelnick")


def test_invalid_frontmatter_does_not_raise():
    fm, raw, body, err = split_frontmatter("---\nfoo: [unclosed\n---\nbody")
    assert fm is None and err and "body" in body


def test_inline_fields_bracket_aware():
    fields, rest = parse_inline_fields("text [sources:: [[A Note]], [[B]]] [status:: ok] end")
    assert fields["sources"] == "[[A Note]], [[B]]" and fields["status"] == "ok"
    assert "text" in rest and "end" in rest and "::" not in rest


def test_document_edits_preserve_human_text():
    doc = NoteDocument.from_text(NOTE)
    before_notes = doc.section_text("notes")
    bid, created = doc.add_claim("A brand new claim.", sources=["src_bbbb"], status="ai-generated", by="test")
    assert created and bid.startswith("c-")
    bid2, created2 = doc.add_claim("a brand new claim", sources=["src_cccc"])
    assert not created2 and bid2 == bid  # idempotent, merges the new source
    assert doc.add_relation("causes", "Plasma Leakage", status="proposed", by="ai")
    assert not doc.add_relation("causes", "Plasma Leakage", status="proposed")
    qid, qcreated = doc.add_question("What determines ADE severity?")
    assert qcreated
    doc.ensure_footnote("src_bbbb", "[[Some Source]]")
    doc.add_history("Test edit")
    out = doc.render()
    reparsed = parse_note(out, "x.md")
    assert doc.section_text("notes") == before_notes
    assert "My own thoughts" in out and "```\n[[Not A Link]] inside code\n```" in out
    claim = next(c for c in reparsed.claims if c.block_id == bid)
    assert set(claim.source_refs) == {"src_bbbb", "src_cccc"}
    assert any(r.rel == "causes" and r.attrs.get("status") == "proposed" for r in reparsed.relations)
    assert "## History" in out and out.index("## Sources") < out.index("## History")


def test_untouched_document_round_trips_exactly():
    doc = NoteDocument.from_text(NOTE)
    assert doc.render() == NOTE


def test_sections_created_in_canonical_order():
    doc = NoteDocument({"id": "x"}, "# T\n\nSome text\n")
    doc.add_relation("related_to", "B")
    doc.add_claim("C1")
    out = doc.render()
    assert out.index("## Claims") < out.index("## Relationships")


def test_set_summary_inserts_after_title():
    doc = NoteDocument({"id": "x"}, "# Title\n\nBody text\n")
    doc.set_summary("Short summary")
    out = doc.render()
    assert out.index("# Title") < out.index("> [!abstract] Summary") < out.index("Body text")
    doc.set_summary("Replaced")
    assert doc.render().count("[!abstract]") == 1 and "Replaced" in doc.render()


def test_strip_markdown():
    plain = strip_markdown("**Bold** [[A|alias]] [x](http://e.com) [status:: ok] ^c-1")
    assert "Bold" in plain and "alias" in plain and "x" in plain and "status" not in plain and "^c-1" not in plain
