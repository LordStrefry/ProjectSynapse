---
id: "research/textbook-evidence"
kind: "research"
status: "active"
created: "2026-12-10T22:21:21+00:00"
---

# Textbook retrieval evidence and research gaps

## Findings

The earlier Cloud audit used a 420-page generated PDF with a known passage on physical page 400,
printed page 380. Ordinary ingestion extracted all 420 pages but its note budget excluded the target.
The internal library returned the correct quotation, section and page labels without a model.
See [Codex baseline audit](../../../docs/CODEX_BASELINE_AUDIT.md) for the exact input sizes, score and
test setup. See [the defect](../issue/textbook-retrieval.md) for acceptance requirements.

## Evidence and open questions

Benchmark direct questions, cross-chapter synthesis, and questions the selected book cannot answer.
Record retrieval candidates and citations independently of model quality. Validate the exact local
owner edition and split-page offsets before calling the real-book defect resolved. Keep the
original PDF, excerpts from private sources and file paths out of this public project memory.
