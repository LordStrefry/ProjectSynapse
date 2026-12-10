---
id: "issue/textbook-retrieval"
kind: "issue"
status: "active"
created: "2026-12-10T22:21:21+00:00"
---

# Ordinary textbook import omits late passages

## Findings

At `6020461`, ordinary upload and ingest apply payload and excerpt limits. At `c602b36` the internal
library can reach later pages, but public import/Ask integration and library backup restoration
are incomplete. The observed defect is searchable content loss through the ordinary path.

## Evidence and open questions

- Provide a host-side import/status path for the existing page importer. Preserve duplicate ordinary
  imports and user edits.
- Ensure the selected document scopes retrieval and generated references resolve to the exact
  indexed passage, printed label and physical page. Reject invalid references. Exclude conversations
  and outside sources from the selected-document evidence path.
- Preserve originals, catalog state, and restartable task context through backup and restore.
- Show extraction limits and failed pages, and run resource tests before promising 2 GB support.

See [retrieval evidence](../research/textbook-evidence.md) and [roadmap](../task/v0-2-roadmap.md).

## Initial integration

The separate [textbook implementation](../session/textbook-citations.md) ships CLI intake and exact
passage inspection on its development branch. The ordinary path and remaining release gates above
still apply.
