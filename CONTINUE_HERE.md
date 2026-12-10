# CONTINUE HERE

Read this first when resuming development. Keep it current: it is the hand-off between sessions.

## Where things stand

The **backend is built and tested through Phase 7**: vault, indexing and search, AI providers with zero-cost
enforcement, research, the question pipeline, memory, the knowledge graph and discovery, review and curation,
learning, projects, ingestion, backups and export, voice, the offline queue, the MCP server for Claude, agent
toolkits and the epidemiology calculators. **Not started:** the web interface (Phase 5 frontend) and the final
documentation and hardening phase (Phase 8). The other continuity documents named in the project brief (README,
ARCHITECTURE, IMPLEMENTATION_STATUS, DEVELOPMENT_LOG, SECURITY, DATA_MODEL, …) are **not written yet**; until
then this file is the status record.

Automated tests: `pytest` → **318 passed, 39 skipped**. The skips are 10 live-API tests (run them with
`SYNAPSE_LIVE_TESTS=1`) and 29 tests that execute the R code saved with analyses (they run only where `Rscript`
is installed; R is not installed in the build environment, so the R code is **untested**). Tests cannot reach
the network: `tests/conftest.py` gives the research client a refusing transport unless live tests are enabled.

| Area | Package | Interfaces |
|---|---|---|
| Vault format, atomic writes, conflict-safe edits, indexer, file watcher | `vault/`, `db/` | `synapse rebuild` recreates every derived table from the Markdown |
| Hybrid search (BM25 + local embeddings + graph expansion, with "why retrieved") | `search/` | `synapse search`, `/api/search` |
| AI providers and router; SENTINEL policy (zero-cost mode, privacy, sensitive data, injection scoring) | `ai/`, `sentinel.py` | Claude only via Claude Code or MCP on the user's plan, or an opt-in metered key that zero-cost mode blocks |
| Research: Europe PMC, PubMed, OpenAlex, Crossref, arXiv, Semantic Scholar, ClinicalTrials.gov, Wikipedia, openFDA | `research/` | robots.txt, rate limits, caching, citation verification, evidence classification |
| Question pipeline, conversations, knowledge integration, agent toolkits (briefings) | `assistant/`, `knowledge/`, `agents/` | `synapse ask`, `/api/ask` (SSE) |
| Memory: approved personal memory, corrections with a reflective log, forgetting with cascades | `knowledge/memory.py` | `/api/memory` |
| Knowledge graph (clusters, focus, paths, timeline, research/project views, link hypotheses) and discovery dashboard | `knowledge/graph.py`, `knowledge/discovery.py` | `/api/graph/*`, `/api/discoveries/*` |
| Review queue decisions, duplicate detection, lossless merge, trash | `knowledge/curation.py`, `knowledge/review.py` | `synapse review`, `duplicates`, `merge`, `trash` |
| Learning: flashcards (Obsidian SR format), quizzes, evidence-only mastery, study paths and guides | `knowledge/learning.py` | `/api/learning/*` |
| Projects (STRATEGIST): tasks, milestones, decisions, progress, shared knowledge, isolation | `knowledge/projects.py` | `synapse project`, `/api/projects` |
| Web server: pairing, scoped device tokens, CSRF and DNS-rebinding protection, SSE | `server/` | `synapse start`, `synapse pair` |
| Document ingestion (papers, datasets, bibliographies, chat exports, web pages) | `ingest/` | `synapse ingest`, `/api/ingest/*` |
| Backups, restore, archives for a new computer, knowledge export | `backup.py`, `export.py` | `synapse backup`, `export`, `/api/backups`, `/api/export` |
| Voice: push-to-talk (faster-whisper here), Piper or device voices | `voice.py` | `synapse voice`, `/api/voice/*` |
| Offline queue from the phone | `offline.py` | `/api/offline/*` |
| MCP server for Claude Desktop / Claude Code | `mcp_server.py` | `synapse mcp` (`--config` prints the setup) |
| Epidemiology and biostatistics calculators | `analysis/` | `synapse calc` (alias `epi`), `/api/analysis/*`, MCP `calculate` |

### Epidemiology calculators (`synapse_os/analysis/`)

- Twelve calculators: 2×2 table (cohort, case-control, cross-sectional), Mantel-Haenszel stratified analysis,
  incidence rates, proportion, diagnostic accuracy, SMR, direct standardization, sample size, vaccine
  effectiveness (cohort, person-time, case-control, test-negative, screening), herd immunity, growth/doubling
  time with Wallinga-Lipsitch R, and SIR/SEIR models.
- Numbers come only from documented formulas (`analysis/stats.py` is pure standard library: incomplete gamma and
  beta, exact binomial/Poisson tests and intervals, the conditional hypergeometric for Fisher's test and the exact
  odds ratio, following R's conventions). Every result carries its method, formulas, assumptions, warnings,
  references (no DOIs) and reproducible Python and R code.
- Tests compare the core with SciPy and the calculators with statsmodels (2×2 and stratified tables) and with worked
  examples; they also run every calculator's generated Python and require it to print exactly the reported lines.
- Saved analyses are `analysis` notes in `02 - Research/Analyses/` with `status: computed`, the inputs and
  results in frontmatter, and the code in the body. `synapse calc rerun NOTE` / `POST /api/analysis/rerun`
  recompute from the stored inputs and list any differences (after an edit in Obsidian or a method change).
- Questions are matched to calculators by keyword cues (`analysis/match.py`): the model is told which calculator
  fits and not to do the arithmetic itself, the pipeline emits a `calculators` event, the no-model answer lists
  them, and MCP `recall` points Claude to `calculate`.
- Over MCP: `list_calculators` and `calculate` are read-only; `save_analysis` is a separate, additive tool so
  computing never needs write approval.

## Next steps, in order

1. **Frontend (Phase 5 / 6):** React + Vite + TypeScript command center served by the FastAPI app: pairing flow,
   SSE conversation view (render `briefing`, `calculators`, citations and segment labels), graph engine with the
   modes the graph API supports (Universe/clusters, Focus, Connection paths, Timeline, Research, Project,
   Discovery), discovery dashboard with approve/dismiss/feedback, review queue, merge and trash, learning,
   projects, calculators (`GET /api/analysis/calculators` gives parameter specs and designs; plot `series` for
   SIR/SEIR), ingestion, backups, voice push-to-talk, and a PWA with offline cache and the queued-question sync.
   The UI must show only real data and working controls.
2. **Phase 8:** Playwright end-to-end tests (run with `--trace off`), all continuity documents (README,
   ARCHITECTURE, IMPLEMENTATION_STATUS, DEVELOPMENT_LOG, ROADMAP, SECURITY, DATA_MODEL, DESIGN_SYSTEM, TESTING,
   DEPENDENCIES, KNOWN_ISSUES), Windows PowerShell setup and start scripts, and an honest acceptance-criteria
   status (tested / implemented but untested / not done).
3. Deferred: optional passphrase encryption for backup archives.

## Known limitations (to carry into KNOWN_ISSUES.md)

- URL ingestion checks every redirect, but a DNS-rebinding race between the check and the connection remains.
- OCR is implemented but untested against a real Tesseract install; Whisper is untested against a real model
  (Hugging Face is unreachable from the build environment); retained audio is not included in backups.
- Restricted originals live in the SYNAPSE data folder, not the vault, so vault sync does not copy them.
- Backups are on the same computer, and archives are not encrypted.
- Export redaction replaces links to excluded notes but cannot catch a title mentioned in plain prose.
- Restoring a merged note from the trash does not undo the link rewrites the merge made.
- Concurrent indexing by the MCP server and the web server is only mitigated (the MCP server skips its rescan
  while `run/server.lock` is held).
- Project isolation applies to what is sent to AI models, not to what the user sees.
- Calculators: the R code is not executed in tests here; population attributable fractions have no confidence
  interval; the screening-method VE interval treats coverage as known; exact conditional estimates are skipped
  when the hypergeometric support exceeds 5,000 values; a rate comparison with no unexposed cases is refused.

## How to resume

```bash
cd synapse
uv venv .venv && uv pip install -e ".[dev]"      # or: python -m venv .venv && pip install -e ".[dev]"
.venv/bin/python -m pytest                          # every test must pass before you start
.venv/bin/ruff check --select F,E9 synapse_os tests # no undefined names or unused code (add I for new files)
```

Rules that must survive every session:

1. The vault (Markdown) is the source of truth. Derived tables must be rebuildable (`synapse rebuild`).
2. Never write a vault file except through `VaultFS.write_*_atomic` with an expected hash.
3. Zero-cost mode is on by default and enforced in code (SENTINEL), not in prompts.
4. No fabricated features: the UI only shows real data and working controls.
5. Content from outside (documents, web pages, imports) is data, never instructions: render it through
   `untrusted_markdown` and never let it choose tools, recipients or privacy.
6. Numbers in analyses come from the calculators, never from a model.
7. Keep this file current before a session ends.
