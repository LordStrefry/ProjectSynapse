# Working on SYNAPSE

Use COMMAND for development planning, review, and significant session handoffs. Start at
[the shared project index](.command/index.md). Default to ECO or STANDARD. Use the existing
[handoff template](.agents/skills/command/templates/session.md) and refresh the index before ending
a significant session. Keep runtime data and personal records out of development memory.

- Read [CONTINUE_HERE.md](CONTINUE_HERE.md) and the
  [Codex baseline audit](docs/CODEX_BASELINE_AUDIT.md) before choosing a task.
  Use current Git history to resolve discrepancies in status documents.
- Keep the existing installation and vault recoverable. Develop against a temporary SYNAPSE home and
  vault with generated fixtures. Keep user documents, databases, credentials and personal data out of
  Git. Use `VaultFS` for vault writes and preserve concurrent edits.
- Keep core workflows usable without a model or paid services. Enforce cost, device scopes and privacy
  in code. Treat imported text and provider output as untrusted data. Preserve exact evidence
  provenance and use deterministic calculators for numerical results.
- Run `.venv/bin/python -m pytest -ra` and
  `.venv/bin/ruff check --select F,E9 synapse_os tests`. From `web/`, use `npm ci`, `npm test`,
  `npm run build`, and `npm run smoke` for frontend changes. The production build is committed in
  `synapse_os/static/`. The smoke runner needs Playwright and Chromium.
- Record the revision, platform and limitations of validation. Keep Windows PowerShell 5.1
  compatibility in mind for the installer and launcher.
