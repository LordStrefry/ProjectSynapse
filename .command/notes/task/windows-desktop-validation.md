---
id: "task/windows-desktop-validation"
kind: "task"
status: "active"
created: "2026-12-10T22:51:46+00:00"
---

# Windows desktop deployment and acceptance

## Outcome

Verify the first independent Windows 11 deployment on Ryzen 7 9800X3D, RTX 4080 16 GB and 32 GB RAM
with installed local Ollama. Preserve the existing app/home/vault as a rollback set. Keep the trial
on loopback, with a separate home and vault. The [deployment runbook](../../../docs/WINDOWS_DESKTOP_DEPLOYMENT.md)
contains exact commands.

## Acceptance criteria

| Gate | Status | Evidence to record |
| --- | --- | --- |
| Windows install and loopback startup | Pending | OS/Python versions, release revision or ZIP checksum, selected paths, health and listener checks |
| Upgrade with copied user data | Pending on Windows | Existing note ID/text, trial schema, matched source paths and intact prior folders |
| Ollama and RTX 4080 offload | Pending | Exact installed tag, quantization, version, SYNAPSE provider, `ollama ps` placement and GPU observation |
| Real OpenStax Biology 2e import | Pending | PDF digest, bytes, book ID, duration, pages read/searchable/failed/empty |
| Book-only citation review | Pending | Exact question, Ollama model, research off, per-claim quotation location, verdict and reason |
| Rollback rehearsal | Pending on Windows | Trial stopped, old home reopened by old app, previous note/health verified |

Use supported, partial, contradicted, or unsupported for each substantive claim. Include physical
PDF page and printed page label where present. A clean pass requires a real Ollama-generated answer
and support for every substantive claim. An extractive fallback is recorded separately.

## Verification

See the [preparation handoff](../session/windows-desktop-preparation.md) for the Linux checks.
Add sanitized Windows results locally. Keep confidential paths, pairing links, and other private
material out of any shared report.
