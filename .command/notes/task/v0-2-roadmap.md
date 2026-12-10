---
id: "task/v0-2-roadmap"
kind: "task"
status: "active"
created: "2026-12-10T22:21:21+00:00"
---

# V0.2 roadmap and release gates

## Outcome

Ship a reliable local research and reading workflow, preserving v0.1 behavior and the owner’s existing
vault. Use the recovered develop implementation as the starting point.

## Acceptance criteria

| Order | Work and ownership | Evidence gate |
| --- | --- | --- |
| 1 | Install/start/upgrade and rollback — Backend, QA | Actual Windows PowerShell 5.1 rehearsal in a disposable copy; pair, start, ask offline, migrate schema and restore pre-upgrade state |
| 2 | Textbook import, retrieval and cites — GENESIS, CORTEX, frontend | Host-side import/status, document-only retrieval, clickable correct passage; generated late-page/multi-section/distractor tests and the owner’s exact textbook |
| 3 | Durable knowledge and library recovery — Knowledge, Backend | Restore fresh home, catalog/originals/reference status and reconcile queue; verify page search and deliberate removal |
| 4 | Local provider — AI Systems, Verification | Real Ollama with cited/unsupported and provider-unavailable cases; measure memory and record the configured model |
| 5 | Research queue continuity — NOCTURNE, QA | Run a bounded scheduled research task across a stop/restart and get an evidence-linked report without duplicated stages |
| 6 | Release verification and performance — QA, Performance, frontend | Linux regressions, real Windows checks, import memory/throughput and Ask latency at representative scale, usable error and progress views |

## Scope and ownership

See [system ownership](../architecture/system-map.md). COMMAND tracks these gates. Prefer small changes
that reuse existing services. Keep resumable browser uploads and measured 2 GB capacity as a companion
milestone. GENESIS can land in stages. Native orchestration, NEXUS and dedicated OBSERVATORY work are
later programs. Automated regressions start with the first change in each workstream.

## Dependencies and priority

Start the textbook work and the Windows rehearsal independently when owners are available. Library
restore and rollback precede release. Device, textbook, real-model and scale gates require their real
fixtures or hardware. Any remaining gate must be recorded explicitly before an owner release decision.

## Verification and evidence

[Development backlog](../../improvements.md) · [baseline tests](../testing/baseline-validation.md)
· [initial handoff](../session/command-integration.md).
