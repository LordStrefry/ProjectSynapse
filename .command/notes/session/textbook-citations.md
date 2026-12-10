---
id: "session/textbook-citations"
kind: "session"
status: "completed"
created: "2026-12-10T22:29:28+00:00"

---

# Local textbook import and passage citations

## Requested outcome

Expose the existing host-side book importer and an Ask workflow that can cite text from a selected
book down to its exact passage.

## Completed work and files

Added `synapse library import`, `synapse library status` and `synapse ask --book`. The existing
NOCTURNE importer runs the book in the background. An explicit `--index-existing` opt-in preserves
the prior ordinary note and retains the stricter privacy classification. Added a read-scoped
catalog API and a book selector to Ask. Clicking a citation opens the matched excerpt and its page
label and section. Book-only turns use private local sessions, exclude prior chat and other
sources, and fall back to retrieved quotes when the model supplies invalid or no passage references.

## Verification

- Linux backend: 559 passed, 39 skipped with the same fail-closed Claude discovery stub as
  [the baseline](../testing/baseline-validation.md). Includes the compatibility check for
  re-indexing a previous upload and the new ERU retry regressions.
- Web: 40 unit tests passed and the production bundle built.
- Browser: 18 Playwright checks passed with installed Chromium, including live queued import,
  book selection, and opening the quoted passage on printed p. 39 (PDF page 43). An earlier
  run exposed a catalog refresh gap during indexing, addressed with library events.
- Ruff and `git diff --check` passed.

## Decisions and outstanding problems

References bind to an indexed passage. Reference checking alone cannot prove that a local model's
statement is entailed by the cited text. Real Windows, exact OpenStax file and real local model
checks, fresh-host library backup and restoration, and resumable browser upload are release work.

## Revision and sources

Base `980f265` on develop `c602b36`; implementation and verification tracked on
`codex/textbook-citations`. See the [roadmap](../task/v0-2-roadmap.md).
