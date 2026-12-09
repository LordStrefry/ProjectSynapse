# CONTINUE HERE

Read this first when resuming development. Keep it current: it is the hand-off between sessions.

## Where things stand

See `IMPLEMENTATION_STATUS.md` for the feature-by-feature status and `DEVELOPMENT_LOG.md` for the history.
Phase 1 (foundation: config, database, vault format, safe file I/O, indexer, note service, CLI) is
implemented and tested. Work continues phase by phase as listed in `ROADMAP.md`.

## How to resume

```bash
cd synapse
uv venv .venv && uv pip install -e ".[dev]"      # or: python -m venv .venv && pip install -e ".[dev]"
.venv/bin/python -m pytest                          # every test must pass before you start
```

Rules that must survive every session:

1. The vault (Markdown) is the source of truth. Derived tables must be rebuildable (`synapse rebuild`).
2. Never write a vault file except through `VaultFS.write_*_atomic` with an expected hash.
3. Zero-cost mode is on by default and enforced in code (SENTINEL), not in prompts.
4. No fabricated features: the UI only shows real data and working controls.
5. Update this file, `IMPLEMENTATION_STATUS.md` and `DEVELOPMENT_LOG.md` before a session ends.
