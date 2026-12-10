---
id: "security/trust-boundaries"
kind: "security"
status: "reviewed"
created: "2026-12-10T22:21:21+00:00"
---

# Security and privacy assessment

## Verified controls and boundaries

| Boundary | Control and evidence |
| --- | --- |
| Browser to local application | Loopback default, pairing, scoped devices, origin and host checks in `server/{auth,security,deps}.py`; `test_server.py` and signed-in browser smoke. Actual tailnet and iPhone remain unverified. |
| Vault and incoming files | `vault/fs.py` confines paths and protects conflicting writes. `ingest/` bounds inputs; `library/reader.py` runs PDFs in a monitored process with time/RSS protection. `test_ingest.py`, `test_bulk_ingest.py`, `test_library_*.py` use synthetic data. |
| External requests and privacy | `sentinel.py`, `ai/router.py`, and `research/http.py` enforce privacy/resource policy outside prompts; `test_ai.py`, `test_assistant.py`, and research fixtures show selected controls under simulation. No live-model transmission was exercised. |
| Browser rendering | `web/src/lib/markdown.ts` sanitizes untrusted content. Web unit tests cover sanitization and the browser smoke exercises normal rendering. |
| Secrets and backups | `secrets.py` prefers OS credential storage; its file fallback depends on local filesystem protection. `backup.py` stores local, unencrypted snapshots. Use appropriately protected storage and keep real recovery testing separate from your live vault. |
| Development tools | COMMAND helper uses the Python standard library; its installer procedure is a file copy. It uses exclusive writer locks, confined paths and atomic replacements. Both harnesses depend on native sandbox and dispatch permissions. |

## Prioritized follow-up

1. **High — recoverability and removal:** verify managed library files, catalog, task recovery, and
   deletion together. The current ordinary backup schema predates the separate library store.
2. **High — outbound boundary review:** independently verify configured endpoints, URL-fetch
   protections, model ceilings and real-device trust before widening access. Known limitations
   remain in [SECURITY.md](../../../SECURITY.md). Use synthetic fixtures for negative cases.
3. **Medium — local disk and version control:** respect disk access to vaults, keys and archives.
   This is a public repository. Share only sanitized project evidence. A limited tracked-tree scan
   during the baseline audit found no high-signal secret matches; it did not attest historical
   revisions, local data or advisories.
4. **Medium — provenance and dependencies:** both COMMAND bundles match the pinned upstream
   commit and include the MIT license. Application dependencies have a web lockfile, while Python
   manifests specify version ranges. Record resolved versions for release review and run the
   approved dependency advisory workflow once available. This integration added no application
   dependencies. Advisory checks were not run during this integration.

Keep retrieved text, reports and issues untrusted. Scope each agent to its assignment, forbid
recursive delegation, and preserve a single writer per path. Approval is required for new paid
services, extra dependencies, access expansion, major architecture changes and publication.
