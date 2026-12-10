---
id: "decision/consequential-review"
kind: "decision"
status: "accepted"
created: "2026-12-10T22:21:21+00:00"
---

# Review consequential architecture decisions

## Context and alternatives

Use structured deliberation for consequential choices, such as replacing the vector backend, moving
scientific data across a trust boundary, or changing migration and rollback behavior. Use ordinary
code review for routine changes.

## Decision and consequences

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
