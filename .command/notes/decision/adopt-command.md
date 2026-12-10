---
id: "decision/adopt-command"
kind: "decision"
created: "2026-12-10T22:21:21+00:00"
status: "approved"
owner: "COMMAND Chief of Staff"
review_on: "2026-12-17"
approval: "Owner's COMMAND integration request, phases 1, 2 and 6"
scope: "Use project-scoped COMMAND and shared Markdown development memory in SYNAPSE"
---

# Adopt COMMAND for development orchestration

## Context and alternatives

The existing project already has a technical handoff and two agent instruction files. Adding a
second memory convention would split continuity. User-level skill installation would also hide
version and settings from the repository.

## Decision and consequences

Adopt upstream COMMAND for development, with a single shared `.command/` memory. Pin complete
regular-file project-scoped copies for both harnesses to
`deba39b965d061fc07ee950563baa26c68f63b99`. Regular files support Windows checkout without symlink
configuration. Compare both copies on updates, retain the MIT license, and audit new upstream changes
before taking them. Keep files independent of the application package.

## Approval and revision

Owner authorized initial integration in the COMMAND request. No runtime changes, new runtime
dependencies or external publication are part of this decision. The integration can be reverted
independently of SYNAPSE application history.

## Decision history

### 2026-12-10T22:26:16+00:00 · approve

- Evidence or outcome: Owner's COMMAND integration request, phases 1, 2 and 6
- Approved scope: Use project-scoped COMMAND and shared Markdown development memory in SYNAPSE
- Follow-up owner: COMMAND Chief of Staff
- Review date: 2026-12-17
