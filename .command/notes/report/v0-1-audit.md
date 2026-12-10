---
id: "report/v0-1-audit"
kind: "report"
status: "verified"
created: "2026-12-10T22:21:21+00:00"
---

# SYNAPSE V0.1 audit and develop comparison

## Scope and evidence

Audited on December 10, 2026 in Linux x86-64. The shipped v0.1 ZIP equals GitHub `main` at
`6020461` except for five CRLF conversions. `develop` at `c602b36` contains the
`cbe7b07` checkpoint and three later commits. The remote advertised no v0.1 tag and package metadata
still reads 0.1.0 on both branches. The unmerged textbook work is outside this audit.

The [prior baseline audit](../../../docs/CODEX_BASELINE_AUDIT.md) preserves the cross-revision
migration and test details. The [validation log](../testing/baseline-validation.md) records the
current checks. Code and test paths below are relative to the repository using the indicated revision.

| Area | V0.1 at `6020461` | Develop at `c602b36` and limits |
| --- | --- | --- |
| Installation and startup | **Verified on Linux** with editable dependencies, CLI startup and signed-in browser smoke. `install.ps1`, `start.ps1`, `*.cmd` are implemented. | **Implemented, untested on Windows.** Scratch Linux upgrade preserved a note and DB integrity. Native install, upgrade, rollback, PowerShell and tailnet tests remain hardware gates. |
| Backend and frontend | **Verified** CLI/FastAPI, shipped React UI, pairing, dashboard, notes, graph, search and extractive Ask through browser smoke. `cli.py`, `app.py`, `server/`, `web/src/`. | **Verified** fixture/UI checks also cover queued research, review and Curricula. App-specific host and offline behavior has limits documented in `KNOWN_ISSUES.md`. |
| Data model and recovery | **Verified** SQLite migrations to schema 6, vault indexing and normal archive restore in `tests/test_backup.py`. | **Partial**: migrations add claims/evidence, task state and batches (schema 9); separate library catalog/originals lack a complete restore path. |
| External research | **Verified with recorded fixtures**: provider handling, cache, merge, ID validation (`research/`, `test_research.py`). | Journals verified against fixtures. **Current live verification pending**: ten live tests explicitly disabled. |
| Ollama and embeddings | **Verified with simulation**: streaming, thought stripping, embedding requests and deterministic fallback in `test_ai.py`. | **Implemented, untested here with a real model or GPU**. Optional neural embeddings remain distinct from the hashing fallback. |
| Graph and Obsidian | **Verified** graph edges/clustering (`test_graph.py`), Markdown/YAML, external file edits and conflict protection (`test_server.py`, smoke). | **Actual Obsidian sync untested here**. Preserved source paths, IDs and Markdown matter across updates. |
| Document ingestion | **Broken for late-passages through ordinary ingest** under the reproduced large-text fixture. The upload route and note text have separate caps. | **Partial**: internal worker, checkpoints, FTS and PDF page labels verified against generated inputs; first-class host/browser intake, visible truncation and large-file proof pending. |
| Retrieval and citations | **Verified** normal local search and known/unknown reference IDs, with simulated and extractive answers (`test_search.py`, `test_assistant.py`). Identifier checks cannot establish claim support. | **Partial**: page citations verified against synthetic pages (`test_library_search.py`), strict selected-book scope and real-book factual synthesis remain release work. |
| Error handling and resources | **Verified with fixtures** for conflicts, refused uploads, provider fallback and job failures. `test_ingest.py`, `test_server.py`, `test_ai.py`. | Worker RSS/time limits and restart are covered in `test_library_core.py`; small synthetic run measured below. Multi-gigabyte, OCR, GPU and sustained load are **untested**. EPUB uses its own in-process reader. |
| Security and privacy | **Verified through tests** for scoped pairing, host/origin checks, no-cost default, vault path confinement and outbound privacy. | Further library recovery and config/operational checks documented in the [security assessment](../security/trust-boundaries.md). No production security certification or live provider use. |
| Distributed and tablet features | Basic remote access and dashboard foundations. | **Planned**: distributed workers, dedicated tablet mode and scheduled daily briefings. |

## Priority and limits

The critical product gap is precise evidence from the actual library after import. In parallel,
verify a real Windows install and rollback. Then validate exact local-model evidence, fresh library
restore and a controlled scheduled research run. The owner’s application data was outside the
audit. See [V0.2 release gates](../task/v0-2-roadmap.md).
