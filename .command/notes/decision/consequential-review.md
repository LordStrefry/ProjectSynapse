---
id: "decision/consequential-review"
kind: "decision"
created: "2026-12-10T22:21:21+00:00"
status: "approved"
owner: "COMMAND Chief of Staff"
review_on: "2026-12-17"
approval: "Owner's COMMAND integration request, phase 5"
scope: "Use the boardroom workflow for consequential SYNAPSE decisions"
---

# Review consequential architecture decisions

## Context and alternatives

Use structured deliberation for consequential choices, such as replacing the vector backend, moving
scientific data across a trust boundary, or changing migration and rollback behavior. Use ordinary
code review for routine changes.

## Decision and consequences

Use the [upstream boardroom procedure](../../../.agents/skills/command/references/boardroom.md).
The chair collects separate assessments before giving them to a critic. Only the chair dispatches.
When available, use two specialist starts plus an independent critic within the recorded budget.
Record exact owner approval for consequential scope, assign a follow-up owner and date, and use
`decisions --state due` during status or handoff.

1. COMMAND records the question, constraints, baseline revision and alternatives, including retaining
   the current design. Pick owners and review criteria sized to the decision.
2. Chief Architect reviews compatibility and rollback. The Performance Engineer measures resource
   use. The Security Engineer examines data and trust boundaries. The Knowledge Engineer measures
   retrieval and provenance. An Independent Reviewer checks claims and failure cases.
3. COMMAND synthesizes evidence and tradeoffs, identifies unknowns and a reversible pilot, and adds
   an indexed decision page with status `proposed`. Obtain owner approval for consequential changes
   before changing status or implementation. Link replacements instead of rewriting history.

## Approval and revision

Process adopted for development under the owner's COMMAND request. This record authorizes no
specific architecture change. Native reviews use scoped tasks within configured budgets; when
unavailable, label the corresponding passes as sequential self-review.

## Decision history

### 2026-12-10T22:26:16+00:00 · approve

- Evidence or outcome: Owner's COMMAND integration request, phase 5
- Approved scope: Use the boardroom workflow for consequential SYNAPSE decisions
- Follow-up owner: COMMAND Chief of Staff
- Review date: 2026-12-17
