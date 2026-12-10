# Known issues and limitations

Newest first within each section. Items move to DEVELOPMENT_LOG.md when they are fixed.

## Not yet verified

- **Windows has never run SYNAPSE.**
  - The install and start scripts were written for Windows PowerShell 5.1 and checked statically: ASCII only,
    balanced brackets, no PowerShell 7 syntax. They have not been executed.
  - The Python code has Windows-specific handling, such as retrying when antivirus or a sync client holds a file
    and rejecting reserved file names. That handling is covered by tests on Linux only.
- **No real iPhone or Tailscale test.** The phone experience was tested with an emulated iPhone over localhost.
  The PWA service worker needs HTTPS, which `tailscale serve` provides; that part is untested.
- **No real language model has been in the loop.** Answers written by Ollama models or by Claude, AI-based
  relation extraction, classification and agent analyses are tested only with simulated providers. Prompt
  quality is unmeasured.
- **Voice is untested** with a real microphone, a real Whisper model or Piper.
- **OCR is untested** with a real Tesseract install.
- **Real journal PDFs** have barely been tried. Extraction of effect estimates and confidence intervals is
  pattern based and will miss or garble some layouts.
- **Europe PMC, Semantic Scholar and Wikipedia** were tested against recorded responses only.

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
- **Screens not built yet:** review queue, duplicates and merge, trash, memory management, learning,
  projects, calculators, restore. These work from the command line and the API.
- **The graph chunk is about 450 kB** and loads when the graph is first opened. The service worker precaches it
  for offline use.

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
