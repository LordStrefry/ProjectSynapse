# Codex baseline audit

December 10, 2026 · Linux x86-64

## Revision and continuity

[GitHub main](https://github.com/LordStrefry/ProjectSynapse/commit/602046121023e8975ccabf6cc67182a9990d9a97)
is the prototype. All 216 files in the supplied ZIP match main after normalizing CRLF in five Windows
scripts. The remote advertised `main` and `develop` and advertised no tags.

The audit used [develop at c602b36](https://github.com/LordStrefry/ProjectSynapse/commit/c602b365946ef7b66fcf44bcf0bcd76150a13380)
on local branch `codex/baseline-audit`. Claude's reported checkpoint `cbe7b07` is an ancestor.
Develop contains 16 commits beyond main, including Tailscale, the incremental library importer, and
library page retrieval. Use that history as the integration base. The named Claude checkpoint and
the documented partial files are already available in Git. A full export is only needed to recover
additional work Claude may have left outside those commits. The repository is public. Keep the
owner's original handoff and personal file or installation details in the private task workspace.

## Validation

Python 3.12.14, Node 24.22.3, npm 11.19.1, Chromium 156, FastAPI 0.167.0, pypdf 7.3.1.
Tests used throwaway homes and vaults. Live research tests were disabled.

| Command or check | Result |
| --- | --- |
| `UV_CACHE_DIR=/workspace/work/uv-cache uv venv .venv` and `UV_CACHE_DIR=/workspace/work/uv-cache uv pip install --python .venv/bin/python -e '.[dev]'` | Editable install passed. |
| `env -u SYNAPSE_LIVE_TESTS timeout 240 .venv/bin/python -m pytest -ra` | Initial run: 552 passed, 39 skipped, 1 failed. See the Claude CLI test finding below. |
| `PATH="/workspace/work/test-tools/bin:$PATH" env -u SYNAPSE_LIVE_TESTS timeout 240 .venv/bin/python -m pytest -ra` | 553 passed, 39 skipped. The temporary `claude` executable exits with code 97 if invoked. The test supplied all simulated provider responses. Skips were 29 R tests and 10 live API tests. |
| `.venv/bin/ruff check --select F,E9 synapse_os tests` | Passed. |
| `npm ci`, `npm test`, `npm run typecheck` in `web/` | Install and typecheck passed. 40 tests passed. |
| `npm run build -- --outDir /workspace/work/synapse-web-build` | Passed. `diff -qr` matched the checked-in static bundle. |
| `NODE_PATH=/workspace/work/smoke-tools/node_modules NODE_OPTIONS=--require=/workspace/work/smoke-tools/chromium.cjs timeout 150 npm run smoke` | 17 passed using Playwright with installed Chromium. The loader only selected the Chromium executable. Checks included pairing, local answers, queue controls, review, curricula, and small batch uploads. |
| Scratch upgrade: `synapse init` then `synapse rebuild` on main and `synapse status` on develop, with the same explicit `--home` | Main schema 6 advanced to 9. SQLite integrity passed before and after. The seeded note kept its ID and exact bytes. The library database remained lazy. |
| `PYTHONPATH=. SYNAPSE_TESTING=1 timeout 100 .venv/bin/python /workspace/work/check_textbook.py` | Reproduced the ordinary import's missing late passage and verified page attribution through the library service. Details below. |
| Tracked-tree filename and high-signal secret-pattern checks on both remote branches | Zero matching filenames or secret signatures in 216 main and 287 develop files. Windows defaults resolve from the user's profile. This limited scan covers the two tracked trees. |

The first backend failure was
`tests/test_assistant.py::test_external_provider_never_sees_notes_above_the_privacy_ceiling`.
The test mocks the subprocess runner but leaves executable discovery intact.
`ClaudeCodeProvider._exe()` finds no `claude` binary in this Cloud workspace, so routing selects
the extractive provider before the mock can inspect the outgoing prompt.

Windows install/upgrade and rollback, real iPhone/Tailscale, Ollama and Claude, OCR and voice, the
owner's OpenStax PDF, multi-gigabyte imports, and overnight operation remain unverified here.

## Implementation map

| Area | Status and evidence |
| --- | --- |
| Local vault, storage, packaging | Python CLI in `cli.py`, service wiring in `app.py`, FastAPI in `server/app.py`, Windows launchers in the repository root. Markdown/YAML via `vault/`, indexed in `home/synapse.db`. Existing unit and smoke coverage includes edits, search, pairing and Forget. |
| Legacy ingestion and library | Standard uploads go through `server/routes/ingest.py` into `ingest/service.py`. The library has a separate SQLite/FTS5 index in `home/library/library.db`, a subprocess reader, and a NOCTURNE import handler in `library/importer.py`. `test_library_core.py` and `test_library_import.py` cover generated documents, checkpointing, failed/empty pages, limits, and removal. Public entry points are incomplete. |
| Search and citations | `search/service.py` combines vault retrieval with lexical library matches and hands the best excerpts to `assistant/pipeline.py`. The library records printed labels, physical pages and outline sections. `test_library_search.py` exercises page citations and privacy. `assistant/citations.py` validates reference IDs. Page provenance and whether a passage supports a generated claim require additional checks. |
| CORTEX, NOCTURNE and review | Implemented in `cortex/`, `nocturne/` and `knowledge/review.py`; wired to web and API. `test_cortex*.py`, `test_nocturne.py` and `test_review_center.py` cover simulated or deterministic reasoning, restart and scheduling, interactive priority and review decisions. Live-model reasoning remains open. |
| GENESIS and journals | Curricula, measured note coverage, learning plans, bulk ingestion and journal monitoring are present. See `test_genesis.py`, `test_bulk_ingest.py` and `test_journals.py`. These checks use synthetic fixtures and recorded responses. |
| Identity, cost and remote access | Default bind is loopback. Pairing, device scopes, host/CSRF checks and SENTINEL cost policy are in `server/`, `sentinel.py` and `ai/router.py`. Zero-cost mode defaults on. Existing tests cover simulated provider routing and security controls. Remote access was checked through tests and local browser status. |
| Distributed workers and tablet dashboard | Dedicated NEXUS and OBSERVATORY work remains roadmap scope. |

## Findings and priorities

1. **Critical for textbook use — ordinary import loses searchable content.** The browser route
   buffers the request and retains the 200 MiB cap. The ordinary PDF extractor reads up to
   2,000 pages and caps combined text at 3,000,000 characters. The searchable Markdown excerpt
   has its own 400,000-character budget. A generated 420-page PDF (292,280 bytes) yielded
   473,958 extracted characters and 713 ordinary note chunks. The target text was on physical page
   400, printed p. 380. Ordinary answer retrieval omitted it. With `app.library.add_file` and
   the real reader subprocess, the same PDF indexed 420 passages with zero failed or empty pages.
   Its single matching FTS candidate had BM25 −10.953. No-model mode quoted the target line and
   attributed it to printed p. 380 (PDF page 400).
2. **High — library integration is partial.** The CLI help has no `library` command and the FastAPI
   router and upload screen expose no resumable library upload. The library config and store
   define upload settings and session records. An authenticated upload protocol and browser resume
   still need to use them. Manual split offsets, large-file stress, quota enforcement at scale,
   and explicit reporting when worker text exceeds the per-page cap remain acceptance work.
3. **High — enforce evidence scope and exact page references.** Ask can disable external research,
   while the local retrieval bundle can still contain claims, memories and earlier conversations.
   Add an explicit selected-document scope before retrieval and carry a stable document/page/passage
   ID into citation validation. Test with competing notes, conversation content and an intentionally
   incorrect page reference.
4. **High — preserve library originals and state on upgrade and recovery.** The backup walker
   captures `home/originals` and the main database's persisted queue. Managed library originals
   live under `home/library/originals`, with separate catalog state. Define and test what a backup
   must cover before recommending it for library use. A fresh restore should reconcile queue
   records with the restored catalog and recover searchable pages. Keep referenced files under
   owner control. For release, test rollback from a pre-upgrade snapshot, including vault and
   persisted state, on Windows.
5. **Normal — keep provider tests hermetic.** Point the failing test at an executable it can discover,
   as `tests/test_ai.py` does, and keep the fake subprocess. Keep the assertion on the actual prompt.
   Check Windows and iPhone workflows with real devices before claiming support at release level.

## First implementation task

Expose the existing importer through a host-side library command, then verify the same retrieval
through the ordinary user-facing Ask entry point. Use the importer, worker, store and queue already
on develop. Start with an explicit local file import and read-only progress. Handle an existing
ordinary-ingest copy of the same file without discarding the owner's note or source. Give the request
a selected-document scope and bind citations to retrieved passages.

Acceptance should use a generated labeled PDF with known answers across at least two sections, a late
page past the ordinary Markdown budget, a distractor note and an earlier AI answer. In no-model mode
the targeted query must show the exact passage, title, physical page and printed label. With a
simulated model, verify the document-only context and reject bogus page citations. Record page and
passage counts, failures and ranking before generation. Then repeat with the owner's exact edition
and local model, using synthetic data in automated tests.

For v0.2, stabilize existing CORTEX, NOCTURNE and review behavior, verify the recovery path and
demonstrate a short scheduled run before overnight use. Reuse the library core for the companion
large-document milestone. Complete resumable browser upload and run 2 GB resource tests separately
from the retrieval fix. Keep NEXUS and OBSERVATORY outside the release candidate.
