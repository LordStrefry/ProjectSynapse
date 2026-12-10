# Development log

Newest first. Each entry says what changed, what was verified, and what was learned.

## 2026-12-10: Tailscale for several devices

**Added:**

- **`synapse remote`** reads `tailscale status --json` and `tailscale serve status --json` (finding `tailscale.exe`
  in Program Files on Windows), lists the devices on the tailnet and a numbered list of what is still to do:
  install, sign in, MagicDNS, HTTPS certificates, Serve, Serve pointing elsewhere or at a sub-path, and Funnel
  (critical). `--serve` runs `tailscale serve --bg <port>` after asking; it never runs Funnel. `--apply` pins the
  address in the settings.
- **The tailnet name is trusted automatically** while Tailscale is connected (`server.trust_tailscale_name`), so
  the old "add it to allowed_hosts and restart" step is gone. A background check every 2 minutes, and straight
  away when an unknown `*.ts.net` name arrives, keeps it current; a request never waits for a command.
- **Pairing links and QR codes** use the tailnet HTTPS address even when the code is created on the computer
  itself. Behind Serve the sign-in cookie is marked Secure.
- **Settings → Devices** shows Ready, Not ready or Exposed, each missing step, and the tailnet's devices; the
  pairing steps cover the iPhone, Windows tablets and laptops. A warning appears when a device opens SYNAPSE
  over plain HTTP, which disables installing, offline use and the microphone.
- **REMOTE_ACCESS.md:** steps for the host, iPhone, tablet and laptops; troubleshooting; a checklist for real
  devices.

**Verified:** 22 new tests with recorded and simulated `tailscale` output and a fake `tailscale` program; full
suite 484 passed, 39 skipped; browser smoke 17 of 17, including the new remote-access check. **Not verified:** a
real tailnet.

## 2026-12-10: Prototype hardening and packaging

**Fixed:**

- **Sign-in links containing `_` were rejected.** About 4 in 10 start-up links failed, because the app read the
  one-time code with a pattern that stopped at `_` (`secrets.token_urlsafe` uses it). The new browser smoke
  test found it. The fix adds `lib/pairing.ts` with unit tests.
- **Study-design labels.** A review that mentioned transmission models was labelled a modeling study, and a
  review summarising randomized trials would have been labelled an RCT. Synthesis designs (meta-analysis,
  systematic, scoping, narrative reviews) and a title naming the article a review are now checked before
  primary designs. MEDLINE's "Observational Study" type is refined from the abstract (cohort, case-control,
  cross-sectional, ecological). With no design words, it becomes a new, conservative "Observational study
  (design not stated)" instead of being assumed to be a cohort.
- **Markdown.** Inline fields whose value is a wikilink rendered with stray brackets. The citation finder's
  global regex could skip a citation because its position carried over between texts.
- **Deleted notes.** A note deleted while open re-requested itself and showed a "not found" error. It now says
  "This note was removed".

**Added:**

- **Forget** on the note screen. It cascades to every derived record; permanent deletion (admin) also clears
  history, trash and backups. This closes acceptance criterion 24 in the app.
- **Settings → Outbound activity:** every research request and external AI call, including blocked ones.
- **Windows packaging:**
  - `install.ps1`, `start.ps1`;
  - double-click wrappers `Install SYNAPSE.cmd`, `Start SYNAPSE.cmd`, `synapse.cmd`;
  - a desktop shortcut with the SYNAPSE icon;
  - `.gitattributes` to keep CRLF line endings for Windows scripts.

  The scripts were statically checked for Windows PowerShell 5.1 but not run on Windows.
- **Tests:** web unit tests (Vitest, 34) and the browser smoke test (`npm run smoke`, 11 checks against a fresh
  install).
- **Documentation:**
  - README;
  - IMPLEMENTATION_STATUS (the 26 acceptance criteria, honestly rated);
  - ARCHITECTURE, DATA_MODEL, SECURITY, DESIGN_SYSTEM, TESTING, DEPENDENCIES, KNOWN_ISSUES, ROADMAP;
  - CLAUDE.md.

**Changed:**

- The graph view now loads only when it is opened. The main bundle dropped from 901 kB to 453 kB (144 kB
  gzipped).
- The unused KaTeX dependency was removed.

**Verified:**

- pytest 326 passed / 39 skipped; Vitest 34 passed; smoke test 11/11 (repeated).
- The activity card was checked in a browser against real research requests.

## 2026-12-10: Web app (commit 642222c)

**Added:** the React command center:

- pairing with a QR code;
- a dashboard with real numbers;
- streaming chat with steps, sources, the notes used, provider and cost;
- notes with two-way editing and a conflict dialog;
- a WebGL graph;
- uploads, discoveries, settings and devices;
- an installable PWA with offline notes and a question queue.

**Verified:** in Chromium on desktop and an emulated iPhone, against a live server and real research sources.

**Learned:**

- sigma 4 sizes items in graph units unless `itemSizesReference: "screen"` is set.
- Its reducers use `labelVisibility` and `visibility`, not v3's `forceLabel`/`hidden`.

## 2026-12-10: Backend phases 2–7

These were built in order, each with its tests:

1. Hybrid search.
2. The intelligence layer and SENTINEL.
3. The research engine, with connectors live-verified against PubMed, OpenAlex, Crossref, arXiv and
   ClinicalTrials.gov.
4. The question pipeline.
5. Memory.
6. The web server and authentication.
7. Document ingestion.
8. Backups and export.
9. Voice and the offline queue.
10. The knowledge graph and discovery.
11. Review, duplicates and merge.
12. Learning.
13. Projects.
14. The MCP server and agent toolkits.
15. The epidemiology and biostatistics calculators.

The commit history has the details (`git log`).

## 2026-12-09: Phase 1 foundation (commit c07e474)

**Built:**

- the vault format;
- VaultFS (confinement, atomic writes, conflict detection, history, trash);
- the SQLite index with migrations;
- the note service;
- the command line.

**Decisions** (see ARCHITECTURE.md):

- The vault is the source of truth.
- SQLite and numpy instead of database servers.
- A web app instead of native apps.
- Claude only through MCP and Claude Code.
- An extractive fallback so SYNAPSE works with no model.

**Environment:** the build machine is Linux with 4 cores, 15.7 GB of RAM and no GPU. It has no Windows, no
iPhone, no Ollama and no Hugging Face access. Defaults were chosen to be conservative and are configurable.
