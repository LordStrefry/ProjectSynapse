---
id: "testing/baseline-validation"
kind: "testing"
status: "verified"
created: "2026-12-10T22:21:21+00:00"
---

# Validation and reproducibility

## Current checks on December 10, 2026

Linux x86-64, Python 3.12.14, Node 24.22.3, npm 11.19.1, Chromium 156. Both checkouts used
scratch vaults. In the commands below, `PYTHON` refers to the existing .venv interpreter and
`TEST_BIN` to a scratch folder with a `claude` executable that exits 97 if invoked. The test fixture
supplied the actual simulated responses. The comparable original run without the stub had one
fixture failure before provider invocation. Neither real Claude nor Ollama was used.

| Revision and command | Result |
| --- | --- |
| COMMAND `deba39b`: `python -m unittest discover -s tests -v` | 6 tests passed, including both portable install layouts, memory preservation, bounded starts, and writer locking. |
| V0.1 `6020461`: `PATH="$TEST_BIN:$PATH" env -u SYNAPSE_LIVE_TESTS timeout 240 "$PYTHON" -m pytest -ra` | 326 passed, 39 skipped. 29 require R and 10 opt in to live research. |
| V0.1 web: `npm ci`, `npm test`, `npm run typecheck`, `npm run smoke` | 34 web tests passed, typecheck passed, 11 browser checks passed. Smoke used Playwright with installed Chromium, and used the scratch Python interpreter. |
| Develop code at `c602b36` in `520c60e` worktree: same pytest command | 553 passed, 39 skipped (same skip reasons). |
| Develop synthetic text check: `PYTHONPATH=. SYNAPSE_TESTING=1 "$PYTHON" /workspace/work/check_textbook.py` | 420 pages, one late-page hit with p. 380 (PDF page 400), 420 indexed passages and zero pages failed or empty. Ordinary search missed the same passage. Linux harness measured 13.94 s wall time and 81,172 KiB peak single-process RSS for the compound check. No combined worker RSS or representative load measured. The script remains a local scratch fixture. |
| Both vendored helpers: `python PATH/scripts/command.py --root . check` | Both passed with 13 indexed notes. |

## Prior Cloud run on develop

The [baseline audit](../../../docs/CODEX_BASELINE_AUDIT.md) records 553 pytest passes and 39 skips
with the discovery stub, 40 Vitest passes, 17 browser checks, lint, typecheck, production build and
artifact comparison. Its separate migration check advanced schema 6 to 9 and confirmed an unchanged
note ID and exact bytes. See that report for the first failing run and exact commands.

## Explicit pending checks

Real Windows install and rollback, actual Ollama and Claude, Obsidian sync, iPhone/Tailscale, OCR,
multi-gigabyte import and long-running scheduled research. Native harness skill-menu discovery was
not exercised. Inspection, the packaged helper smoke paths, and the upstream layout test verify
the portable installation, not live discovery in a freshly launched agent host.
