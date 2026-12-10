---
id: "session/knowledge-atlas"
kind: "session"
status: "completed"
created: "2026-12-10T22:45:09+00:00"
---

# Knowledge Atlas relationship inspector

## Requested outcome

Make links explorable in the existing SYNAPSE graph. Show a relationship's direction, provenance,
and attached evidence.

## Completed work and files

- `synapse_os/knowledge/graph.py` and `server/routes/graph.py` expose a read-scoped detail endpoint
  for an indexed connection. It follows the direction already computed by the graph and resolves
  attached source references to notes where the link is unambiguous.
- `web/src/views/Graph.tsx` opens an inspector from graph edges and from the selected note's
  keyboard-accessible relationship list. The panel shows both endpoints, recorded status, origin,
  declaring note and available sources. The existing PWA bundle was rebuilt.
- The API and browser checks use synthetic vault notes. No new graph database or model is required.

## Verification

- Linux backend: 560 passed, 39 skipped using the fail-closed Claude test discovery stub.
- Graph and graph API focused run: 13 passed.
- Web build/typecheck and 40 web unit tests passed.
- Chromium smoke: 19 checks passed. The regression opens the relationship from a note panel, follows
  an attached evidence note, and reopens the same relationship directly from its graph edge.
- Ruff, the Markdown memory checks for both harnesses, and Git whitespace validation passed.

## Decisions and outstanding problems

The inspector presents the metadata on the indexed relationship. An attached source does not
establish that its text supports the relationship. References without an unambiguous matching note
remain visible as unresolved. No changes were made to source notes or relationship review behavior.

## Revision and sources

Base `bdad3ef`, textbook import and passage citations. Work tracked on `codex/knowledge-atlas`.
