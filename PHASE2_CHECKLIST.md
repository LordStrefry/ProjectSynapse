# Phase II checklist and development ledger

This file tracks the Phase II brief ("Scientific Intelligence, Autonomous Learning and Distributed Computing").
Each item has a measurable acceptance test. Status words follow [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md):

- **Unit-tested**, **integration-tested** or **browser-tested**: a test in this repository shows it working.
- **Simulated**: tested against a simulated model, network or device.
- **Implemented, untested**: the code exists but has not been run in the conditions that matter.
- **Not built**.

## Phase 0: preservation and review (done 2026-12-10)

| Step | Result |
|---|---|
| Preserve v0.1.0 | Annotated tag `v0.1.0` on commit `6020461`. `main` is left at v0.1.0. |
| Development branch | `develop`, created from `v0.1.0`. |
| Secrets audit | The working tree and every commit were searched for API keys, tokens and private keys, using the patterns for Anthropic, OpenAI-style, AWS, GitHub, Slack, Google, Hugging Face and Tailscale keys. The only matches are fake keys in `tests/test_ai.py` that test the key detector. There are no `.env` or key files. Every commit author is `SYNAPSE Builder <noreply@anthropic.com>`. |
| Personal details | Two were found in source defaults: a university name in the Education keyword list (`knowledge/taxonomy.py`), and a field of study in the wording of the "graduate" explanation level (`assistant/prompts.py`). Both are now generic. Your background now belongs in the learner profile, which is stored locally (see MENTOR below). The v0.1.0 history still contains the keyword. It is not a credential, and rewriting history would break the preserved release. |
| Baseline tests (v0.1.0) | pytest **326 passed, 39 skipped**. Vitest **34 passed**. Type check clean. Ruff clean. Browser smoke test **11/11**. |
| Vault compatibility | Phase II adds fields and sections but never renames existing ones. Notes written by v0.1 parse unchanged, and the old tests still pass on every commit. |

## What exists and what needs expanding

| Brief area | Already in v0.1 | Phase II work |
|---|---|---|
| CORTEX agents | 10 agents with personas and vault briefings; one question pipeline | A staged investigation workflow in which agents do distinct jobs; depth chosen by question complexity and available resources |
| Evidence and consensus | Study-design classifier; evidence levels; retraction flag | GRADE-inspired certainty with explicit reasons; consensus categories; a candidate layer for unverified knowledge |
| Claim verification | Identifier lookup with title match; lexical "support" score | Per-claim evidence records: supports, partly supports, contradicts, not addressed or not verifiable, with the quote, its location, and whether it came from the abstract or the full text |
| NOCTURNE queue | `jobs` for uploads and backups; offline question queue | Durable research tasks: states, dependencies, three queues, retries with backoff, checkpoints, pause, resume and cancel, limits, schedules, recurring monitors |
| Knowledge gaps | Discovery suggests "explore" for concepts that have no note | Three kinds of gap (SYNAPSE doesn't know, the literature is thin, an open question); deduplication; queued within limits |
| Review center | `review_items` with 12 kinds; command line only | Severity and category; new flag kinds; a review screen in the app |
| GENESIS | None | Curricula in 5 levels with prerequisites, equations and terms; measured coverage |
| Ingestion | Single files and web addresses | ZIP (safe extraction), folders, RIS, BibTeX, EPUB, JSON; fast pass now, deep analysis queued |
| Sources | Europe PMC, PubMed, OpenAlex, Crossref, Semantic Scholar, arXiv, ClinicalTrials.gov, Wikipedia, openFDA, SearXNG | Journal monitoring through Crossref metadata; preprint servers through Europe PMC |
| NEXUS | Hardware detection for `synapse doctor` | Worker registration, capability reports, leases, resource limits, game and idle detection |
| OBSERVATORY | Command center with real counts | Fullscreen tablet mode driven by real events; daily briefings |
| COMPANION | PWA, offline queue for questions and notes | Research requests from the phone that stay queued offline; widget data endpoint; Siri Shortcuts and a Scriptable widget as zero-cost stand-ins for a native widget |
| MENTOR | Flashcards, quizzes, mastery from graded answers | A learner profile per discipline, separate from what SYNAPSE knows; prerequisite checks against curricula |
| CENTRAL ARCHIVE | Backup, verify, restore, export (command line); export button | Archive screen; partial exports (discipline, project); import with preview that never overwrites |
| SENTINEL | Zero-cost and privacy rules in code; confirmations; audit log | Configurable approval rules for autonomous work |
| Benchmarks | None | Scripts for ingestion, search, inference and graph rendering |

## V0.2 Scientific intelligence (highest priority)

| # | Item | Acceptance test | Status |
|---|---|---|---|
| 2.1 | Claim verification records | For a claim and a source text, SYNAPSE records a verdict, a verbatim quote from the source and its location (abstract, or the named full-text section). A number in the claim that the source does not report is never marked as supported. A negated finding is marked as contradicting or for review, never as supporting. | Unit-tested: `test_cortex.py` (quoted passage and location, missing number, null result in another clause, hedged source) |
| 2.2 | Citation states | The API distinguishes: identifier exists, content retrieved, content supports the claim, content contradicts it, not verifiable now (offline, paywalled or no abstract). | Unit- and integration-tested: `test_cortex.py` (verdicts, unreadable or title-only sources, API routes) |
| 2.3 | Abstract vs full text | Every verdict names its basis. Abstract-only verdicts are labelled as abstract-level. | Unit-tested: `test_full_text_passages_are_labelled_full_text`, `test_aggregate_support_and_abstract_level_label` |
| 2.4 | Evidence certainty | For a set of evidence records, a certainty of high, moderate, low or very low, with each reason for lowering or raising it. It is always labelled as an automated assessment, not a formal GRADE review. | Unit-tested: `test_certainty_is_grade_inspired_and_labelled_as_automated` |
| 2.5 | Consensus categories | Claims are categorised: foundational, established consensus, strongly supported, preliminary, emerging, disputed, retracted, unanswered, SYNAPSE hypothesis. Consensus needs a review-level source and consistency, never just a count. | Unit-tested: `test_consensus_is_not_a_vote_count` |
| 2.6 | Candidate layer | Unverified and AI-generated claims are shown as candidate knowledge and are never offered as evidence for new claims. | Unit-tested: `test_a_note_of_yours_is_never_evidence_for_a_claim` (only source and document notes are read as evidence) |
| 2.7 | CORTEX workflow | A complex question runs the 13 stages and records which agent and provider did each one. A routine question runs a short plan. With no model, every stage still produces honest deterministic output. | Integration-tested with a simulated model and with no model: `test_cortex_workflow.py`. Not tried with a real model |
| 2.8 | Persistent queue | Tasks survive a restart: a task interrupted mid-run resumes from its last checkpoint and does not repeat completed stages. | Integration-tested: `test_requests_are_classified_queued_and_survive_a_restart`, `test_an_interrupted_task_resumes_from_its_checkpoint` |
| 2.9 | Queue controls | Pause, resume, cancel, retry and priority, with dependencies respected. A failure caused by the network retries with exponential backoff, up to a limit. | Integration-tested: `test_pause_resume_and_cancel_include_sub_tasks`, `test_failures_are_retried_with_backoff_then_reported` |
| 2.10 | Three queues | An interactive question is answered while a background task runs; background work yields at stage boundaries. | Integration-tested: `test_background_research_gives_way_to_your_questions` |
| 2.11 | Schedules | Windows such as overnight or weekends, idle-only, plugged-in-only, CPU and memory ceilings. A task outside its window waits, and the reason is shown. | Unit-tested with simulated readings: `test_recurrence_and_schedule_windows`, `test_schedule_power_and_load_gates`. Battery and idle sensors untested on Windows |
| 2.12 | Decomposition | A broad request becomes child tasks with dependencies, within limits on depth and number of tasks. | Integration-tested: `test_a_learning_request_is_split_into_questions_then_summarized` |
| 2.13 | Gap identification | Gaps are recorded in three distinct kinds, deduplicated against existing tasks and gaps, and prioritised. Repeat investigation of a topic is blocked by a cooldown. Depth, time, storage and request limits stop runaway expansion. | Integration-tested: `test_gaps_are_recorded_once_and_kept_apart`, cooldown, request-budget and daily-limit tests in `test_nocturne.py` |
| 2.14 | Flags | Contradictions, weak support, retracted sources, methodological weaknesses, emerging work, open questions, missing foundations, interdisciplinary openings and approval requests appear in the review center, never as interruptions. | Integration-tested: `test_review_center.py`; flags from claims in `test_cortex.py` |
| 2.15 | Review center and research screens | Browser tests: submit a request, watch its progress, pause and resume it, see flags, and approve or dismiss them. | Browser-tested: smoke checks "queue research, pause it, resume it and cancel it" and "the review center shows a flag and records the decision" |

## V0.3 to V0.6

| # | Item | Acceptance test | Status |
|---|---|---|---|
| 3.1 | GENESIS curricula | Curriculum files for the priority disciplines, in 5 levels with prerequisites. Prerequisites form an acyclic graph (tested). | Unit-tested: `test_genesis.py` (10 curricula, 121 units; a cycle is reported as a problem) |
| 3.2 | Coverage | Per unit, level and discipline: acquired, indexed, synthesised, verified, connected, awaiting review, computed from the vault (tested). | Integration-tested: `test_coverage_measures_each_state_from_the_vault`; browser-tested on the Curricula screen |
| 3.3 | Bulk ingestion | ZIP with limits (zip-bomb ratio, size, file count, path traversal, links), folders, RIS, BibTeX, EPUB, JSON; duplicates skipped by hash (tested). | Integration-tested: `test_bulk_ingest.py` (ZIP limits, traversal, links, encryption, folders, EPUB and DRM); RIS, BibTeX and JSON in `test_ingest.py`; browser-tested batches |
| 3.4 | Publication monitoring | A recurring monitor records only new items since its last run, from free metadata sources; journals by ISSN (tested with recorded responses). | Integration-tested with recorded responses: `test_journals.py`, `test_monitoring_repeats_and_flags_only_new_notable_evidence`. Checked once against the live Europe PMC and Crossref (2026-12-10) |
| 4.1 | NEXUS workers | Register with a code, report capabilities, lease a task that matches, heartbeat; a lost worker's lease expires and the task is reassigned (tested with two processes). | Not built |
| 4.2 | Resource rules | CPU, memory, GPU and temperature limits; a full-screen game pauses background work (Windows API; untested on Windows). | Not built |
| 4.3 | Archive center | Export a discipline or a project; import a vault with a preview; never overwrite (tested). | Not built |
| 5.1 | OBSERVATORY | A fullscreen mode in which every animation is triggered by a real event from the server (browser-tested). | Not built |
| 5.2 | Daily briefing | Built only from recorded activity, with links to the evidence; explanation levels (tested). | Not built |
| 5.3 | Phone research requests | Queued offline on the phone and sent when the computer is reachable, never duplicated (emulated). | Not built |
| 5.4 | Widget data | A read-only summary endpoint; Scriptable widget and Siri Shortcut instructions (untested on iOS). | Not built |
| 6.x | FRONTIER | Living reviews, contradiction analysis, hypothesis records with every required field; no automatic claims of discovery. | Not built |

## Hardware validation still needed (cannot be done in the build environment)

See [VALIDATION_CHECKLIST.md](VALIDATION_CHECKLIST.md) once it is written. In short:

- Windows install and start.
- A real iPhone over Tailscale.
- A real Ollama model on the RTX desktop.
- Claude through Claude Code or MCP.
- Microphone and Whisper.
- Workers on the Zephyrus and the tablet.
- Game detection while a game is running.
- Benchmarks on each machine.
