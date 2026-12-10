# Implementation status

Last updated: 2026-12-10. Version 0.1 is the working prototype (tag `v0.1.0`). Phase II is in progress on
the `develop` branch: V0.2 and V0.3 are built; V0.4 to V0.6 are not.

Status words in this document:

- **Tested**: an automated test or a recorded browser check shows it working. Phase II rows say which kind:
  - **unit-tested**: one function or class, in isolation;
  - **integration-tested**: through the app's services, database and vault, or through the HTTP API;
  - **browser-tested**: in Chromium against a fresh install (`npm run smoke`);
  - **simulated**: against a simulated model, network, sensor or device.
- **Real-model-tested** and **tested on physical hardware**: nothing yet. No real language model, Windows PC,
  iPhone, microphone or GPU was available to the build environment.
- **Implemented, untested**: the code exists but has not been run in the conditions that matter, such as on
  Windows, on a real iPhone, or with a real AI model.
- **Partial**: some of it is missing.
- **Not built**: planned only.

## Where the prototype was built and checked

- **Machine:** Linux, 4 CPU cores, no GPU, Python 3.13. The iPhone was emulated in Chromium with Playwright's
  iPhone 13 profile.
- **Not available:**
  - No Windows machine or real iPhone.
  - No Ollama, so no local language model.
  - Claude Code was not used as a provider, to avoid spending the account's usage on tests.
  - No real Tailscale. `synapse remote` and the trusted tailnet name were tested with simulated `tailscale` output.
  - No Hugging Face downloads, so no Whisper or model2vec models.
- **Research sources:** checked live against PubMed, OpenAlex, Crossref, arXiv and ClinicalTrials.gov.
  Europe PMC, Semantic Scholar and Wikipedia were not reachable from the build network, so they were tested
  against recorded responses only.
- **Phase II live check (2026-12-10):** Europe PMC was reachable, though slow (5 to 54 seconds a query) and with
  occasional 500 and 503 errors. All 24 monitored journals were found in its index, and monitor tasks ran
  against the live Europe PMC and Crossref. Everything else in Phase II was tested with recorded responses.

That means anything involving a **language model writing text** has been tested only with simulated models.
The default "no model" mode, which answers with quoted, cited passages, is what was checked end to end.

## Phase II (V0.2 and V0.3)

Each row's acceptance test, and the tests that show it, are in [PHASE2_CHECKLIST.md](PHASE2_CHECKLIST.md).

| Capability | Status | In the app |
|---|---|---|
| Claim verification: a verdict, a verbatim quote and its location; abstract-level or full-text basis; five citation states | Unit- and integration-tested | Each note shows its claims' status; a "Check claims" task in the research queue. The quotes and locations are in the API only (`/api/cortex/claims/{id}`) |
| Evidence certainty (GRADE-inspired, labelled as automated) and consensus categories | Unit-tested | API only |
| Candidate layer: unverified and AI-written claims are never evidence for new claims | Unit-tested | API only |
| CORTEX investigation: 13 stages with the agent and provider for each; a short plan for routine questions | Integration-tested with a simulated model and with no model; **not tried with a real model** | Ask → reasoning depth; the appraisal panel |
| NOCTURNE research queue: three queues, checkpoints, retries with backoff, pause, resume, cancel, dependencies | Integration-tested | Research queue screen (browser-tested) |
| Schedules: time windows, idle-only, plugged-in-only, CPU and memory ceilings | Unit-tested with simulated sensor readings; battery and idle sensors **untested on Windows** | The research queue shows whether each queue may run and why; schedules are set with `synapse config` |
| Decomposition of broad requests, with depth and task-count limits | Integration-tested | Sub-tasks shown under their parent |
| Knowledge gaps in three kinds, deduplicated, with cooldowns and budgets | Integration-tested | Research queue → gaps |
| Flags and the review center | Integration-tested | Review center (browser-tested) |
| GENESIS curricula: 10 disciplines, 121 units in 5 levels, 781 concepts, 24 cross-discipline links | Unit-tested (prerequisites must be acyclic) | Curricula screen (browser-tested) |
| Measured coverage: acquired, indexed, synthesized, verified, connected, awaiting review | Integration-tested | Curricula screen |
| Learning a unit, level or discipline, planned from the curriculum | Integration-tested | Curricula → Learn this unit or level |
| Bulk ingestion: ZIP archives with limits, folders, EPUB, RIS, BibTeX, JSON; a quick pass now and analysis later | Integration-tested; browser-tested batches | Add documents |
| Journal monitoring: 24 journals by ISSN through Europe PMC and Crossref, new items only | Integration-tested with recorded responses; one live run | Research queue → journals to watch |
| NEXUS workers, resource rules, archive center | **Not built** (V0.4) | |
| OBSERVATORY, daily briefings, phone research requests, widget data | **Not built** (V0.5) | |
| FRONTIER: living reviews, hypothesis records | **Not built** (V0.6) | |

## The 26 acceptance criteria

| # | Criterion | Status | Evidence and limits |
|---|---|---|---|
| 1 | Install and launch | **Partial** | Launch is tested on Linux by `npm run smoke`, which starts a fresh install. The Windows scripts (`install.ps1`, `start.ps1`, `.cmd` wrappers) are written and statically checked but **never run on Windows**. |
| 2 | Open the command center | **Tested** | Browser checks and the smoke test: sign-in link, dashboard with real counts, no console errors |
| 3 | Ask a general knowledge question | **Tested without a model** | The answer is built from notes and sources, with citations, at no charge. Written, synthesised answers need Ollama or Claude: tested only with simulated providers. |
| 4 | Ask a scientific research question | **Tested** | Live: the Wolbachia/dengue question returned 8 real sources (including the 2021 NEJM trial and an arXiv preprint flagged as not peer reviewed) in about 21 s |
| 5 | Retrieve existing knowledge | **Tested** | The same answer cited 7 of your notes, each with the reason it was retrieved |
| 6 | External research through supported sources | **Tested** | Live for five sources; three others against recorded responses (see above) |
| 7 | Answer with verifiable citations | **Tested** | Citations refer only to retrieved records (DOI, PMID or URL); the citation-checking tests reject invented ones |
| 8 | Structured Obsidian notes | **Tested** | Conversation and source notes with YAML frontmatter, in the right folders |
| 9 | Meaningful graph relationships | **Partial** | Relations you write (`causes:: [[X]]`) and source links are tested. Without a model, SYNAPSE itself only adds "mentions"/"related" links (by design: co-occurrence is never promoted to causation). Typed relations from AI extraction are tested only with a simulated model. |
| 10 | Inspect the graph | **Tested** | Browser: renders, finds a note, panel with its relations, discipline filter |
| 11 | Close and reopen without loss | **Tested** | Reloading a conversation restores it; `synapse rebuild` recreates every index from the vault (automated test) |
| 12 | Related question in a new conversation | **Tested (automated)** | Earlier conversations are retrieved as episodic memory |
| 13 | Retrieve from a previous conversation | **Tested (automated)** | As above, with the conversation cited |
| 14 | Upload a research paper | **Tested** | Browser upload of Markdown and CSV; PDF extraction with generated PDFs (automated). Not yet tried on a broad set of real journal PDFs. |
| 15 | Extract and preserve findings | **Partial** | Deterministic extraction of metadata, sections, effect estimates and confidence intervals is tested, kept apart from AI interpretation. Real journal PDFs vary widely and have barely been tried. |
| 16 | Search everything | **Tested** | Keyword, filters, graph expansion and the vector search, each result saying why it was found. Vectors here came from the built-in hashing embedder, which matches word forms, not synonyms. The neural model2vec model that the installer adds could not be downloaded in the build environment. |
| 17 | Edit in Obsidian, see it in SYNAPSE | **Tested** | An edit written to the file appeared in the open note within 2–4 s (smoke test). Not tried with the Obsidian app itself, which writes files the same way. |
| 18 | Access from the iPhone | **Implemented, untested** | Works in the emulated iPhone (pairing, chat, notes, offline). The Tailscale path (Serve check, trusted tailnet name, pairing link with the `https://…ts.net` address, Secure cookie behind Serve) is integration-tested with simulated Tailscale output and browser-tested with simulated Serve headers. Not tried on a real iPhone or a real tailnet. |
| 19 | Authenticate from another device | **Tested** | Single-use pairing codes, scoped device tokens, lock-out after repeated failures, sign-out (automated and emulated phone) |
| 20 | Voice interaction | **Implemented, untested** | Push-to-talk upload, local transcription and spoken answers exist. Never run with a real microphone or a real Whisper model. |
| 21 | Talk to a specialised agent | **Tested without a model** | The chat has an agent picker (SCHOLAR, CRITIC, MENTOR …). Without a model, agents give structured briefings rather than written analysis. |
| 22 | Discovery recommendations | **Tested, quality limited** | Approve, dismiss and feedback work. In a small test vault most suggestions are "possible connection" (see KNOWN_ISSUES). |
| 23 | Correct inaccurate information | **Partial** | Editing a note in the app or in Obsidian works. The correction workflow, which keeps the old claim as outdated and writes the Reflection Log, works through the API and for Claude over MCP, but has **no button in the app yet**. |
| 24 | Delete knowledge and derived records | **Tested** | **Forget** on a note removes the file (to SYNAPSE's trash), index rows, vectors, links, claims and memories. Permanent deletion also clears history and backups. Covered by automated tests and the smoke test. |
| 25 | Export and restore | **Tested (automated)** | Export to Markdown, JSON, CSV and GraphML; backup, verify, restore and archive for a new computer. Export has a button; restore is command-line only. |
| 26 | No extra fees | **Tested** | Zero-cost mode is on by default; metered providers are blocked in code; cost-relevant settings need `--yes` |

## Robustness scenarios from the brief

| Scenario | Status | Where |
|---|---|---|
| No internet | **Tested** | `tests/test_research.py`, `test_assistant.py`; the app shows an offline banner and queues questions (emulated phone) |
| Claude unavailable | **Tested** | `tests/test_ai.py`: the router falls back and reports why |
| Local model unavailable | **Tested** | Falls back to the no-model mode; SYNAPSE keeps working |
| Duplicate document upload | **Tested** | `tests/test_ingest.py` (content hash) |
| Invalid citations | **Tested** | `tests/test_research.py`, `test_agents.py` |
| Conflicting evidence | **Tested** | Claims marked disputed and kept, never overwritten (`test_memory.py`, `test_curation.py`) |
| Sync conflicts | **Tested** | Changed-on-disk detection with a side-by-side choice (browser); conflict-copy files go to the review queue (`test_indexer_notes.py`) |
| Malicious instructions in documents | **Tested** | Injection scoring and untrusted wrapping (`test_ai.py`, `test_ingest.py`, `test_research.py`) |
| Unauthorised phone connections | **Tested** | `tests/test_server.py`: no token, wrong host, cross-site requests, lock-out |
| Interrupted file writes | **Tested** | `tests/test_vault_fs.py`: atomic replace, stale temp files cleaned |
| Database recovery | **Tested** | `synapse rebuild` from the vault; restore from backup (`test_backup.py`) |
| Unapproved charges | **Tested** | `tests/test_ai.py`, `test_server.py` |

## By area

| Area | Backend | In the app | Notes |
|---|---|---|---|
| Vault, notes, two-way edits | Tested | Tested | Conflict dialog when a file changed while you were editing it |
| Search | Tested | Tested | |
| Questions, research, citations | Tested | Tested | Streaming steps, sources, notes used, follow-ups, provider and cost shown |
| Memory (episodic, semantic, procedural, personal, reflective) | Tested | Partial | No memory-management screen yet; personal memory is only written when you ask |
| Knowledge graph | Tested | Tested (one view) | The graph API supports focus, paths, timeline, research and project views; the app shows the overall view, find and focus. The other modes and 3D are **not built** in the interface. |
| Discoveries | Tested | Tested | |
| Review queue | Tested | Tested | The review center (Phase II) |
| Duplicates, merge, trash | Tested | Not built | Command line: `synapse duplicates`, `merge`, `trash` |
| Learning (flashcards, quizzes, study paths) | Tested | Not built | API only |
| Projects | Tested | Not built | `synapse project` and the API |
| Epidemiology calculators | Tested | Not built | `synapse calc`, the API, and Claude over MCP; the R code is generated but not executed in tests |
| Document upload | Tested | Tested | OCR is implemented but untested with a real Tesseract |
| Phone: pairing, offline, queue | Tested | Tested (emulated) | Real iPhone untested |
| Other devices over Tailscale: `synapse remote`, `--serve`, Settings → Devices status | Tested (simulated Tailscale) | Tested (simulated) | Real tailnet untested; see REMOTE_ACCESS.md |
| Voice | Implemented | Implemented | Untested with real audio and models |
| Agents | Tested | Tested (picker) | |
| MCP server for Claude Desktop / Claude Code | Tested | n/a | Never connected to a real Claude Desktop here |
| Backups and export | Tested | Partial | Back up and export buttons; restore is command line |
| Outbound activity log | Tested | Tested | Settings → Outbound activity |
| Windows install and start | Written | n/a | You reported it running on Windows on 2026-12-10 (an upload was attempted). Not run or measured here. |
