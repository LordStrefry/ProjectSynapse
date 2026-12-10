---
id: "session/command-upstream-update"
kind: "session"
status: "completed"
created: "2026-12-10T22:26:16+00:00"
---

# COMMAND upstream update and boardroom adoption

## Requested outcome

Recheck the COMMAND folder for newly added agents and reconcile the SYNAPSE integration with upstream.

## Completed work and files

Fetched `LordStrefry/Command` and advanced both installed copies from `deba39b` to
`918a2875c929f5c3f91ceb3fe4ee0856ff67bef8`. This adds a formal boardroom workflow and three
portable role briefs: Independent Critic, Research Methods Specialist and Data Steward. The
harness remains responsible for native agent dispatch and permissions.

Re-ran the upstream initializer to add executive context while preserving the existing notes and
configuration. Updated the specialist inventory and migrated the two previously accepted
decisions to the new approval fields using the owner's integration request. Set December 17, 2026
as the first local review date. This is a ledger date and does not create a scheduled task.

## Verification

`python -m unittest discover -s tests -v` at `918a287`: 11 passed. Both installed helpers passed
`check` with 14 indexed notes. Both bundles match each other and the pinned upstream files, with
the license included. The CLI listed the two decisions due at the chosen date, confirmed the
exact adoption scope, and reported zero delegation allowance for a worker.

## Decisions and outstanding problems

The CLI checks local recorded approval and scope. The chair verifies approval with the owner.
Native skill-menu discovery still needs a fresh Codex or Claude Code session if the host has
not refreshed its skill catalog. This update adds no application runtime changes.

## Next steps and revision

Use `decisions --state due` in status and handoffs. See the [integration handoff](command-integration.md)
for v0.1 and develop history and the [roadmap](../task/v0-2-roadmap.md) for release work.
