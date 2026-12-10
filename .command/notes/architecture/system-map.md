---
id: "architecture/system-map"
kind: "architecture"
status: "active"
created: "2026-12-10T22:21:20+00:00"
---

# SYNAPSE architecture and subsystem inventory

## Runtime and storage

`synapse_os/cli.py` registers CLI entry points and `synapse_os/app.py` wires services.
`synapse_os/server/app.py` serves FastAPI and the built React/TypeScript PWA from `synapse_os/static/`.
`synapse_os/mcp_server.py` serves a separate stdio integration. `synapse_os/workers.py` starts local
jobs and NOCTURNE. Auth, local binding and provider policy surround these entry points.

| Store | Ownership and recovery |
| --- | --- |
| Scientific Obsidian vault | Human-owned Markdown and YAML; write through `vault/fs.py`; `vault/indexer.py` reindexes note-derived records and graph links. |
| SYNAPSE home | `synapse.db` in WAL mode stores derived indexes **and** durable conversations, review state and queues; `db/migrations/` advances v0.1 schema 6 to develop schema 9. Backup/restore is separate from rebuild. |
| Document library | `home/library/library.db` holds catalog, page provenance, and FTS5 passages; `library/originals/` holds managed files. References stay at their existing paths. |
| Development knowledge | `.command/` holds engineering tasks, decisions, evidence and handoffs. Both harnesses can contribute. The application and scientific vault do not depend on it. |

## Subsystem ownership and acceptance

Paths and tests refer to `develop` at `c602b36`. See [audit](../report/v0-1-audit.md) for status by revision.

| Subsystem and owner | Interfaces and dependencies | Verified scope, gap and acceptance |
| --- | --- | --- |
| **ERU — Scientific Research Engineer** | `research/{engine,connectors,http,journals}.py` and recorded provider fixtures. Serves Ask/CORTEX and NOCTURNE. | Implemented and verified against fixtures in `tests/test_research.py` and `test_journals.py`. Current live providers were not exercised. Require budgeted search with provenance, deduplication and honest offline/partial results. |
| **CORTEX — Scientific Verification Specialist**, with AI Systems Engineer | `cortex/{workflow,service,claims,critique,certainty}.py`, `assistant/pipeline.py`, Ask API/CLI, SQLite migration 0007, ERU, AI router and SENTINEL. | Stages, claim verdicts and deterministic fallback verified by `test_cortex*.py`. Exact support remains broader than reference-ID checking. Require real local-model tests for missing, contradictory and correctly cited passages. |
| **NOCTURNE — Autonomous Systems Engineer** | `nocturne/{service,store,gates,runner,handlers}.py`, migration 0008, tasks API/CLI and Research/Review UI. Four queues (interactive, background, deep, ingest), local leases, checkpoints and ownership. | Fixture and browser coverage for restarts, controls and interactive priority. Require one scheduled, bounded run across restart with a clean evidence report before overnight use. |
| **GENESIS — Knowledge Engineer**, with Backend Engineer | `genesis/{catalog,coverage}.py`, curricula API/UI, `ingest/`, `library/`, separate FTS5, NOCTURNE ingest queue. | Curricula and generated PDF/EPUB cases verified by `test_genesis.py` and `test_library_*.py`. Public library entry points and full restore are partial. Require source-scoped page evidence, resumable import and recovery. |
| **NEXUS — Distributed Systems Engineer** | `hardware.py` and `remote.py` provide host/device foundations. Current workers and lease locks act on one machine. | Distributed work remains planned. Require authenticated registration, capability matching, bounded leases, revocation and disconnect recovery before adding distributed inference. |
| **OBSERVATORY — Frontend Engineer** | `web/src/views/Dashboard.tsx`, `server/routes/system.py` and events; graph and task controls draw from existing state. | Dashboard foundations verified in browser smoke. Tablet mode and scheduled daily briefings are planned. Require real state, timestamped errors, accessible device layout and auditable briefings. |
| **COMMAND — Chief of Staff and Knowledge Manager** | Project-scoped skills, standard-library helper and `.command` index. Relies on the active harness for permissions and delegation. | Initialized and checked in the integration branch. Require both copies to pass `check`, one shared index, clear ownership and a verified handoff with each significant session. |

## Engineering organization

| Specialist role | Responsibility |
| --- | --- |
| Chief Architect | System boundaries, architecture decisions and cross-subsystem consistency |
| Backend Engineer | Python services, API contracts, migrations, persistence and failure recovery |
| Frontend Engineer | Interfaces, accessibility, visualization and browser verification |
| Scientific Research Engineer | ERU search, provider coverage and literature provenance |
| AI Systems Engineer | Ollama, model routing, embeddings, resource budgets and fallback |
| Knowledge Engineer | Obsidian, graph semantics, ingestion and indexing |
| Scientific Verification Specialist | CORTEX evidence quality, claim support and exact references |
| Autonomous Systems Engineer | NOCTURNE scheduling, checkpoints and bounded research |
| Distributed Systems Engineer | NEXUS device and worker coordination |
| Security Engineer | Privacy, permissions, dependency risk and safe disclosure |
| QA Engineer | Test matrix, regression evidence and release gates |
| Performance Engineer | CPU, GPU, memory, latency and throughput measurements |
| Knowledge Manager | Project history, evidence traceability and handoffs |
| Independent Critic | Challenge assumptions and ask for evidence that could change a boardroom recommendation |
| Research Methods Specialist | Review study controls, statistical assumptions and reproducibility |
| Data Steward | Review provenance, rights, quality and the data lifecycle |

Roles are scoped assignments. COMMAND selects the smallest set that can verify the active task,
assigns a single writer per path, and records native dispatch or sequential self-review in the handoff.
