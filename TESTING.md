# Testing

Testing has three layers. Every layer must pass before a commit.

## 1. Backend (pytest)

```bash
.venv/bin/python -m pytest                           # about 30 s
.venv/bin/ruff check --select F,E9 synapse_os tests  # undefined names, syntax errors
```

- **Latest result** (2026-12-10): **326 passed, 39 skipped**. Ruff is clean.
- **The 39 skips:**
  - 10 live tests that call the real research APIs. Run them with `SYNAPSE_LIVE_TESTS=1`.
  - 29 tests that execute the R code saved with analyses. They run only where `Rscript` is installed.
- **No network.** The suite cannot reach the internet: `tests/conftest.py` gives the research client a
  refusing transport, and `tests/fake_servers.py` and `research_fixtures.py` provide recorded responses.
- **AI providers are simulated** in tests. No test needs Ollama, Claude or a key.
- **Independent oracles:** SciPy and statsmodels check the epidemiology calculators, and every calculator's
  generated Python code is executed and must print exactly the reported numbers.
- **Coverage, by file:**

| Area | Files |
|---|---|
| Vault safety | `test_vault_fs.py` (confinement, atomic writes, conflicts, history, trash) |
| Indexing and notes | `test_indexer_notes.py`, `test_markdown.py` |
| Search | `test_search.py` |
| AI and cost policy | `test_ai.py` (routing, fallbacks, zero-cost blocking, privacy ceiling, injection) |
| Research | `test_research.py` (connectors on recorded data, evidence classification, citation checks) |
| Question pipeline | `test_assistant.py` |
| Memory and curation | `test_memory.py`, `test_curation.py` |
| Graph | `test_graph.py`, `test_graph_api.py` |
| Knowledge extraction and classification | `test_knowledge.py` |
| Learning, projects, agents | `test_learning.py`, `test_projects.py`, `test_agents.py` |
| Live research APIs (opt-in) | `test_live_research.py` |
| Server | `test_server.py` (auth, pairing lock-out, CSRF, host checks, API) |
| Ingestion | `test_ingest.py` (generated PDFs, Office files, duplicates, sensitive-data scan) |
| Backups and export | `test_backup.py`, `test_backup_api.py`, `test_export.py` |
| Voice and offline queue | `test_voice_offline.py` |
| MCP server | `test_mcp.py` |
| Calculators | `test_epi.py` |

## 2. Web unit tests (Vitest)

```bash
cd web && npm test
```

Latest result: **34 passed** (2026-12-10). The tests cover:

- the streaming-response parser (every way a message can be split across network chunks);
- Markdown rendering and sanitising, wikilinks, callouts, inline fields and citation links;
- date and number formatting;
- reading the sign-in code from a link.

## 3. Browser smoke test (Playwright)

```bash
cd web && npm run smoke        # KEEP=1 keeps the temporary folder, HEADED=1 shows the browser
```

The test starts a **fresh SYNAPSE** with a temporary home and vault, signs in with the start-up link, and checks
in Chromium:

1. Sign-in with the start-up link.
2. Dashboard numbers equal the server's.
3. Creating a note.
4. **An edit written to the file on disk appears in the open note.**
5. Search finds the note.
6. A question is answered from your own notes, at no charge (research off: no internet needed).
7. The graph draws and finds the note.
8. Discoveries open.
9. The device list shows this computer.
10. **Forget** removes the note from the vault, the API and search.
11. No page errors, console errors or server errors along the way.

On a failed check it saves a screenshot and the server's output and keeps the folder.

- **Latest result:** 11 of 11, repeated several times (2026-12-10).
- **It already caught a real bug:** sign-in links containing `_` were cut short in about 4 of 10 starts.
- **It needs Playwright with Chromium,** which is not a project dependency:
  `npm install --no-save playwright && npx playwright install chromium`.

## Manual checks done with a browser (2026-12-10)

All checks used a desktop window of 1440×900 and Playwright's iPhone 13 emulation, against a live server with a
scratch vault:

- **Pairing:** pairing an emulated phone with a code and a QR.
- **Research question:** a live research question on Wolbachia and dengue, with real sources and citations.
- **Edit conflict:** the "changed on disk while you were editing" conflict dialog.
- **Uploads:** Markdown and CSV, classed Private.
- **Offline on the phone:**
  - the banner and the cached notes;
  - a question queued while offline, sent after reconnecting and answered.
- **Outbound activity:** the table showing the real research requests.
- **Removed note:** a note deleted on disk while open shows "This note was removed".

## Not tested anywhere yet

These items are also in IMPLEMENTATION_STATUS.md:

- Windows;
- a real iPhone and Tailscale;
- a real language model (Ollama or Claude);
- real voice;
- real OCR;
- a broad set of real journal PDFs.

## Rules

- Never weaken a test to make it pass. When a test is wrong, fix the test, and say in the commit what was wrong
  with it. When the code is wrong, fix the code.
- New behaviour comes with a test at the lowest layer that can show it.
- Browser checks use `--trace off` unless a trace is needed.
