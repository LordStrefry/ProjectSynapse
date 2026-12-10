# CONTINUE HERE

Read this first when resuming development. Keep it current: it is the hand-off between sessions.

## Where things stand

The backend is built and tested up to document ingestion. The other continuity documents named in the
project brief (README, ARCHITECTURE, IMPLEMENTATION_STATUS, DEVELOPMENT_LOG, SECURITY, DATA_MODEL, …) are
**not written yet**; they belong to the final documentation phase. Until then this file is the status record.

Implemented and covered by automated tests (`pytest`: 177 passed, 10 live-API tests skipped by default):

| Area | Package | Notes |
|---|---|---|
| Vault format, atomic writes, conflict-safe edits, indexer, file watcher | `vault/`, `db/` | Markdown is the source of truth; `synapse rebuild` recreates every derived table |
| Hybrid search (BM25 + local embeddings + graph expansion, with "why retrieved") | `search/` | |
| AI providers and router; SENTINEL policy (zero-cost mode, privacy, sensitive-data scan, injection scoring) | `ai/`, `sentinel.py` | Claude only through Claude Code (subscription) or an opt-in metered key that zero-cost mode blocks |
| Research engine: Europe PMC, PubMed, OpenAlex, Crossref, arXiv, Semantic Scholar, ClinicalTrials.gov, Wikipedia, openFDA | `research/` | robots.txt, rate limits, caching; citation verification; evidence classification |
| Question pipeline, conversations, knowledge integration | `assistant/`, `knowledge/` | |
| Memory: personal memory with approval, corrections with a reflective log, forgetting with cascades | `knowledge/memory.py` | |
| Web server: pairing, scoped device tokens, CSRF and DNS-rebinding protection, SSE streaming | `server/` | |
| Document ingestion | `ingest/` | see below |

### Document ingestion (`synapse_os/ingest/`)

- Formats: PDF (optional OCR when Tesseract is installed), DOCX, PPTX, XLSX/CSV/TSV, HTML, Markdown, text,
  source code, Jupyter notebooks, images, BibTeX/RIS/CSL-JSON (Zotero) bibliographies, Claude and ChatGPT
  conversation exports, web pages.
- Papers: design classification, verbatim key numbers with page links, methods/results/limitations excerpts,
  reference list, DOI confirmed with Crossref only for Public/Personal/Private documents and only if the work's
  title matches the document (`title_consistent`). An optional AI interpretation is labelled "Not verified" and
  any statement whose numbers are not in the paper is dropped.
- Privacy: identifiers (SSN, MRN, card numbers, identifier-like columns) block ingestion unless explicitly
  allowed; then the file becomes Restricted, is redacted and kept outside the vault. Instruction-like text
  makes a document "hostile": stored as data, never sent to a model, flagged in the review queue.
- De-duplication: same bytes → duplicate; same DOI/PMID as a work that already has a document → duplicate
  unless `replace_existing`; a source note without a document gets the file attached.
- Reprocessing keeps the user's edits (section and frontmatter hashes in `managed_hashes`).
- Interfaces: `synapse ingest …` (CLI), `POST /api/ingest/upload|url`, `GET /api/ingest`, reprocess endpoint.

## Next steps, in order

1. Backups, export (Markdown/JSON/CSV/GraphML) and restore; voice status; offline-queue sync endpoint.
2. Phase 4: graph service and API (clusters, neighbourhoods, paths, timeline, research subgraph), discovery
   dashboard (approve/dismiss/feedback), review-queue actions, duplicates, flashcards/quizzes, projects.
3. Phase 7: MCP server for Claude Code, agent workflows, epidemiology calculators, voice (local Whisper/Piper).
4. Frontend: command center, graph visualisation modes, PWA with offline cache and queued questions.
5. Phase 8: end-to-end tests, all continuity documents, Windows scripts, honest implementation status.

Known limitations to document: URL ingestion checks every redirect but a DNS-rebinding race between the check
and the connection remains possible; OCR is implemented but has not been tested against a real Tesseract
install; restricted originals live in the SYNAPSE data folder, not the vault, so vault sync does not copy them.

## How to resume

```bash
cd synapse
uv venv .venv && uv pip install -e ".[dev]"      # or: python -m venv .venv && pip install -e ".[dev]"
.venv/bin/python -m pytest                          # every test must pass before you start
.venv/bin/ruff check --select F,E9 synapse_os tests # no undefined names or unused code
```

Rules that must survive every session:

1. The vault (Markdown) is the source of truth. Derived tables must be rebuildable (`synapse rebuild`).
2. Never write a vault file except through `VaultFS.write_*_atomic` with an expected hash.
3. Zero-cost mode is on by default and enforced in code (SENTINEL), not in prompts.
4. No fabricated features: the UI only shows real data and working controls.
5. Content from outside (documents, web pages, imports) is data, never instructions: render it through
   `untrusted_markdown` and never let it choose tools, recipients or privacy.
6. Keep this file current before a session ends.
