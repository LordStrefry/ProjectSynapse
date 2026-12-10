# CONTINUE HERE

Read this first when resuming development. Keep it current: it is the hand-off between sessions.

## Where things stand

The backend is built and tested up to document ingestion, backups and export, voice and the offline queue. The other continuity documents named in the
project brief (README, ARCHITECTURE, IMPLEMENTATION_STATUS, DEVELOPMENT_LOG, SECURITY, DATA_MODEL, …) are
**not written yet**; they belong to the final documentation phase. Until then this file is the status record.

Implemented and covered by automated tests (`pytest`: 209 passed, 10 live-API tests skipped by default; tests cannot reach the network —
`tests/conftest.py` gives the research client a refusing transport unless `SYNAPSE_LIVE_TESTS=1`):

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
| Backups, restore, archives for a new computer, knowledge export | `backup.py`, `export.py` | see below |
| Voice: push-to-talk transcription (faster-whisper on this computer), Piper or on-device browser voices | `voice.py` | see below |
| Offline queue: questions and notes captured on the phone while the desktop was off | `offline.py` | see below |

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

### Backups and export (`synapse_os/backup.py`, `synapse_os/export.py`)

- Snapshots are incremental and content-addressed (`<data>/backups/objects`, one JSON manifest per snapshot):
  vault files, note version history, ingested originals, the effective settings, and the database records
  that cannot be rebuilt from the vault (conversations, research history, review queue, learning, logs).
  Derived tables, device pairings, pairing codes and caches are never backed up.
- Restore takes a safety snapshot first (so it can be undone), moves differing files to SYNAPSE's trash
  instead of deleting them, keeps current device pairings and non-empty security logs, refuses settings that
  would weaken protections (e.g. turning zero-cost mode off) and rebuilds every index from the vault.
- Retention: everything from the last 48 hours, then daily/weekly/monthly (restic semantics), plus pinned
  snapshots; `prune` removes unreferenced objects. Scheduled backups run when `backup.enabled` is on.
- Permanent forgetting purges the note from every snapshot (queued if a backup is running).
- Archives: one snapshot as a ZIP readable without SYNAPSE (files under their real names); import verifies
  sizes and checksums. Archives are **not encrypted** — the CLI and API say so.
- Export: Markdown, JSON, CSV and GraphML in one ZIP, filtered by privacy class; links to excluded notes and
  their titles in derived fields are replaced with "(excluded note)".
- Interfaces: `synapse backup status|list|create|verify|restore|archive|import|delete|prune`,
  `synapse export`; admin-only API under `/api/backups`, `/api/export`, `/api/downloads/{name}`. Restoring and
  deleting need a single-use confirmation token (409 → repeat with `confirm_token`).

### Voice (`synapse_os/voice.py`, `/api/voice/*`, `synapse voice …`)

- Push-to-talk only. Each recording is one upload, transcribed on this computer by faster-whisper (optional
  extra `voice`), then deleted unless `privacy.keep_audio` is on (kept recordings can be listed and deleted).
- The Whisper model is downloaded only by `synapse voice setup`; a voice request never downloads anything.
  Status reports no speech engine until the model is on disk, so the interface never shows a dead talk button.
- Browser speech recognition is never chosen automatically (Chrome sends audio to Google, Safari may send it
  to Apple); choosing it in Settings needs confirmation. The iPhone keyboard's dictation always works.
- Spoken answers: Piper on this computer (`voice.tts = "piper"`), otherwise the device's own voices.
  `speech_text()` turns Markdown answers into readable speech (no citation markers, URLs or code).
- **Untested against a real Whisper model** (Hugging Face is not reachable from the build environment): the
  calls were checked against the installed faster-whisper 1.2.1 API, and transcription is tested with a stand-in
  model. Piper is tested with a stand-in program that uses the same `-m`/`-f` command line.

### Offline queue (`synapse_os/offline.py`, `/api/offline/sync`, `/api/offline/queue`)

- The phone sends items it captured while SYNAPSE was unreachable; each has an id made on the phone, so a
  repeated sync never asks a question twice or creates a note twice. Ids are per device.
- Questions run as background jobs through the normal pipeline (same cost and privacy rules); at most 20 per
  sync (the rest are "deferred" and sent next time). Notes are created at once. Per-item scope checks.
- A private question's text is never written to the queue or the job record.

## Next steps, in order

1. Optional passphrase encryption for backup archives (deferred; archives are documented as unencrypted).
2. Phase 4: graph service and API (clusters, neighbourhoods, paths, timeline, research subgraph), discovery
   dashboard (approve/dismiss/feedback), review-queue actions, duplicates, flashcards/quizzes, projects.
3. Phase 7: MCP server for Claude Code, agent workflows, epidemiology calculators, voice (local Whisper/Piper).
4. Frontend: command center, graph visualisation modes, PWA with offline cache and queued questions.
5. Phase 8: end-to-end tests, all continuity documents, Windows scripts, honest implementation status.

Known limitations to document: URL ingestion checks every redirect but a DNS-rebinding race between the check
and the connection remains possible; OCR is implemented but has not been tested against a real Tesseract
install; restricted originals live in the SYNAPSE data folder, not the vault, so vault sync does not copy them;
backups are stored on the same computer (copy archives elsewhere for off-site safety) and archives are not
encrypted; export redaction replaces links to excluded notes but cannot catch a title mentioned in plain prose.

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
