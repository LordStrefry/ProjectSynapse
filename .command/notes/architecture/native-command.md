---
id: "architecture/native-command"
kind: "architecture"
status: "proposed"
created: "2026-12-10T22:21:21+00:00"
---

# Future native scientific orchestration

## Proposal

Keep development orchestration in this repository's COMMAND skill. A future application feature can
reuse the principles without depending on a Codex or Claude Code session. The following stages are
proposals and require their own review before implementation.

1. **Bounded local pilot.** Reuse `cortex/workflow.py` for a typed, sequential plan and stage outputs:
   retrieve → verify → report. Pass stable document/page/source identities and evidence verdicts.
   Reuse the same answer and evidence interfaces used by the existing client. Start with synthetic
   fixtures, the extractive fallback, and an explicitly approved local Ollama configuration.
2. **Durable execution.** Extend the existing NOCTURNE runner and SQLite checkpoint pattern after
   verifying migration needs. Persist plan version, stage state, evidence pointers, committed output IDs
   and timing in runtime data. Keep user-authorized writes idempotent and funnel them through review
   and VaultFS. Surface current state and cancellation through the existing API/events.
3. **Resource-aware concurrency.** Introduce bounded read-only parallel work only when representative
   measurements justify it. Use shared atomic reservation of model and network budgets before starting
   work, then settle reservations and release on cancellation. The current AI budget's check and spend
   are separate operations, with context-local tracking. Treat hard parallel caps as unproven until
   reservation and propagation tests pass. Leave distributed runs to a separately reviewed NEXUS phase.

## Boundaries and gates

SENTINEL remains authoritative for outbound policy and model routing. Roles receive narrowly defined
operations. Validate typed model output and user intent at the caller. Preserve cancellation,
foreground priority and existing privacy classifications. Expose evidence and limitations for review.

Test deterministic fallback, malformed model output, invalid evidence references, restart at every
checkpoint, idempotent saves and cancellation first. Measure memory/CPU and answer latency before any
parallel pilot. Require worker authentication, lease expiry, explicit authorization and disconnect
recovery before moving execution off host. The owner has not approved a runtime architecture change.
