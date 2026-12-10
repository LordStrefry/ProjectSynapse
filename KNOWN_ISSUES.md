# Known issues and limitations

Newest first within each section. Items move to DEVELOPMENT_LOG.md when they are fixed.

## Not yet verified

- **Windows: one user report so far.** On 2026-12-10 you reported that SYNAPSE ran on Windows far enough to
  upload a document, and that it refused the 382.7 MB OpenStax Biology 2e PDF because of the 200 MB upload limit.
  Nothing else about the Windows install has been reported or measured yet.
  - The install and start scripts were written for Windows PowerShell 5.1 and checked statically: ASCII only,
    balanced brackets, no PowerShell 7 syntax. This session could not execute them.
  - The Python code has Windows-specific handling, such as retrying when antivirus or a sync client holds a file
    and rejecting reserved file names. That handling is covered by tests on Linux only.
- **No real iPhone or Tailscale test.** The phone experience was tested with an emulated iPhone over localhost.
  The Tailscale support (`synapse remote`, the trusted tailnet name, pairing links with the tailnet address, the
  **Settings → Devices** status) was tested against recorded and simulated `tailscale` output and a fake
  `tailscale` program, and in a browser that sent the headers Tailscale Serve sends. It has not run on a real
  tailnet. The JSON layout of `tailscale status` and `tailscale serve status` can change between Tailscale
  versions; SYNAPSE reads it defensively, but a new layout could make it report "Serve is not set up" wrongly.
  REMOTE_ACCESS.md ends with the checklist to run on your devices.
- **No real language model has been in the loop.** Answers written by Ollama models or by Claude, AI-based
  relation extraction, classification and agent analyses are tested only with simulated providers. Prompt
  quality is unmeasured.
- **Voice is untested** with a real microphone, a real Whisper model or Piper.
- **OCR is untested** with a real Tesseract install.
- **Real journal PDFs** have barely been tried. Extraction of effect estimates and confidence intervals is
  pattern based and will miss or garble some layouts.
- **Semantic Scholar and Wikipedia** were tested against recorded responses only. Europe PMC was reached live
  in Phase II.
- **The CORTEX investigation has not run with a real model.** Its stages were tested with a simulated model and
  with no model.
- **Schedule sensors on Windows:** the battery, idle-time and full-screen readings are untested on Windows; the
  tests use simulated readings.
- **Journal monitoring** was run live once (2026-12-10); every other test uses recorded responses.

## Behaviour to improve

- **The no-model answer quotes raw note syntax.** It can quote Markdown such as "Relationships: - causes::"
  and memory lines verbatim. It reads poorly but is not wrong.
- **Source abstracts can contain run-together citation numbers** from the publisher's text.
- **Discovery suggestions in a small vault** are mostly "possible connection". The more specific kinds need
  more notes and typed relations.
- **Study-design labels for abstracts without publication-type metadata come from keyword rules.** They can
  still be wrong, and every source note records `design_basis` so you can see why. Fixed on 2026-12-10: a review
  that mentioned trials or models was labelled as a trial or a model.
- **The offline banner on the phone is tall.**
- **Graph modes in the interface:** only the overall view, find and focus. Paths, timeline, research, project,
  discovery modes and 3D exist in the API or are planned (see ROADMAP.md).
- **Screens not built yet:** duplicates and merge, trash, memory management, learning, projects, calculators,
  restore. These work from the command line and the API.
- **The graph chunk is about 450 kB** and loads when the graph is first opened. The service worker precaches it
  for offline use.

## Phase II limits

- **Textbook import and backup.** Use `synapse library import` for host-side PDF/EPUB indexing and
  select the book in Ask to inspect the cited passages. Ordinary upload still caps the searchable
  PDF excerpt. Resumable browser uploads, fresh-host library restore and representative large-book
  limits remain open. The [baseline audit](docs/CODEX_BASELINE_AUDIT.md) records the synthetic
  reproduction before the local library entry point was added.

- **Europe PMC is slow and sometimes fails.** Queries took 5 to 54 seconds in the live check, with occasional 500
  and 503 errors. A journal monitor then searches that journal in Crossref instead; if no index answers, the task
  waits and says why.
- **Crossref records often have no abstract.** Items from Crossref-indexed journals (Physical Review Letters, and
  any fallback) are judged on the title alone, and the report marks them "record only, no abstract".
- **A monitor adds at most 12 new items per run.** The rest are listed under "Found but not added" and are not
  marked as seen, so a later run can add them while they are inside its 14-day lookback.
- **The journal list is fixed at 24.** Adding a journal means adding it to `research/journals.py` with ISSNs
  checked against Crossref. One monitor can watch at most 12 journals.
- **Topic matching needs every word of the topic.** Synonyms and abbreviations are missed: "AMR" does not match
  "antimicrobial resistance".
- **Without a model, claim checks compare words and numbers.** A source that makes the same point in other words
  can come out as "not addressed". The certainty and consensus labels are automated approximations, not a GRADE
  review, and say so.
- **Curricula are outlines, not textbooks.** Coverage counts curriculum concepts that have a note in your vault;
  it does not measure understanding. A note counts only if its title or one of its aliases matches the concept's
  name or one of the curriculum's aliases for it.
- **EPUB books with DRM are refused,** and so are encrypted ZIP archives.

## Security and privacy limits (also in SECURITY.md)

- **Web-page ingestion has a DNS-rebinding window.** It checks the address of every redirect, but a DNS
  answer could change between that check and the connection.
- **Backups are not encrypted** and live on the same computer. Copy archives somewhere safe yourself.
- **Export redaction is incomplete.** It replaces links to excluded notes but cannot catch a title mentioned in
  plain prose.
- **Restricted originals stay out of vault sync.** They live in SYNAPSE's data folder, not in the vault.
- **Project isolation** applies to what is sent to AI models, not to what you can see.
- **The fallback secrets file is plain text.** It is used only where the operating system has no keyring (not on
  Windows), is protected by file permissions only, and the command line says so.

## Data-model edge cases

- Restoring a merged note from the trash does not undo the link rewrites the merge made.
- Concurrent indexing by the MCP server and the web server is mitigated, not prevented: the MCP server skips its
  rescan while the server lock is held.

## Calculators

- The generated R code is not executed in tests here, because R is not installed in the build environment.
- Population attributable fractions have no confidence interval.
- The screening-method vaccine-effectiveness interval treats coverage as known.
- Exact conditional estimates are skipped when the hypergeometric support exceeds 5,000 values.
- A rate comparison with no unexposed cases is refused rather than estimated.
