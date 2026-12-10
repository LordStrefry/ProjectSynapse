# SYNAPSE

**A personal, local-first knowledge system built around an Obsidian vault.** You ask questions; SYNAPSE starts
from what you already know, researches free scholarly sources when that is needed, answers with citations, and
files what is worth keeping as ordinary Markdown notes linked into a knowledge graph. Everything runs on your
own computer and costs nothing.

> **Status: working prototype (version 0.1).** The core workflow works end to end and is covered by automated
> tests: ask, research, cite, save to the vault, graph, search, Obsidian edits, uploads, discoveries, phone
> pairing, offline use and backups. It has **not yet been run on Windows or on a real iPhone**: it was built
> and tested on Linux with an emulated iPhone. [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) lists
> exactly what is tested, what is implemented but untested, and what is not built yet.

## What it does

- **Answers from your knowledge first.** It shows the notes and earlier conversations it used, and why each
  one was retrieved.
- **Researches when needed.** Free sources only: PubMed, Europe PMC, OpenAlex, Crossref, arXiv, Semantic
  Scholar, ClinicalTrials.gov, Wikipedia and openFDA.
  - It respects their rate limits and robots.txt, and never bypasses paywalls.
  - Every citation points to a record it actually retrieved, with a study-design and evidence label.
  - Preprints are marked as not peer reviewed.
- **Keeps the vault as the source of truth.**
  - Notes are plain Markdown with YAML frontmatter and `[[wikilinks]]`, readable in Obsidian without SYNAPSE.
  - Edits made in Obsidian appear in SYNAPSE within seconds.
  - SYNAPSE never overwrites a file that changed since it last read it; it shows you both versions instead.
- **Builds a typed knowledge graph.** Relations such as *causes*, *prevents* or *is associated with* carry
  provenance and confidence. A causal link stays "proposed" until an external source supports it.
- **Is honest about evidence.** It keeps retrieved evidence, AI synthesis and speculation apart. AI-generated
  text is never treated as verified. Corrections keep the old conclusion and the reason it changed.
- **Takes your documents.** Papers (PDF), Word, Excel and CSV, slides, Markdown, web pages, bibliographies and
  chat exports.
  - Uploads are classed **Private** by default and are scanned for sensitive data.
  - Duplicates are recognised by content hash.
- **Suggests things to explore** on a discovery dashboard, from a local analysis of your notes. Nothing is
  researched until you approve it.
- **Works from your iPhone** as an installable web app over your own private network. It also works offline,
  with cached notes and queued questions.
- **Costs nothing.** Zero-cost mode is on by default and is enforced in code: no paid service can be called
  while it is on.

## Install on Windows

You need Windows 10 or 11 and an internet connection for the first install. No administrator rights are
needed, and nothing is installed system-wide.

1. **Get the SYNAPSE folder.**
   - If you received a ZIP file: right-click it, choose **Properties**, tick **Unblock**, then **OK**. Without
     this, Windows may refuse to run the scripts.
   - Extract it to a folder **outside OneDrive**, for example `C:\Users\<you>\SYNAPSE`.
2. **Double-click `Install SYNAPSE.cmd`.** It:
   - finds Python 3.10 or newer. If there is none, it offers to install Python 3.12 for your account with
     winget, and asks first.
   - creates a private Python environment in `.venv` inside the folder.
   - installs SYNAPSE and its free, open-source dependencies.
   - creates a **new** vault at `C:\Users\<you>\SYNAPSE Vault`. To choose another place, run
     `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Vault "D:\Notes\SYNAPSE Vault"`.
   - offers a desktop shortcut.

   It never takes over an existing Obsidian vault.
3. **Double-click `Start SYNAPSE.cmd`** (or the desktop shortcut).
   - Your browser opens the command center and signs in by itself, using a one-time link.
   - Keep the SYNAPSE window open while you use it, and close it to stop SYNAPSE.
   - After the first time, open <http://127.0.0.1:8765/>; your browser stays signed in.
4. **In Obsidian**, choose *Open folder as vault* and pick the vault folder.

Running the installer again updates SYNAPSE and keeps your settings and vault. Other options:

- `-Voice`: local speech recognition.
- `-Ocr`: text recognition for scanned PDFs. It also needs [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki).
- `-NoEmbeddings`: skip the small local search model.

On macOS or Linux, run these instead:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[embeddings]"
.venv/bin/synapse init
.venv/bin/synapse start
```

## Choosing the intelligence (all free)

SYNAPSE always tells you which provider answered each question and whether it cost anything.

| Option | What you get | Set-up |
|---|---|---|
| **No model** (default) | Answers built from your notes and the sources it retrieves: quoted, cited passages, with no AI-written synthesis. Search, graph, notes, research and uploads all work. | Nothing |
| **Local model with [Ollama](https://ollama.com)** (recommended) | Written answers, classification, extraction and summaries, entirely on your computer | Install Ollama, then run `.\synapse.cmd doctor` (below) |
| **Claude on your existing plan, through Claude Desktop** | Claude, in Claude Desktop, reads and searches your knowledge base and can save notes to it | `.\synapse.cmd mcp --config` prints the lines to paste into Claude Desktop's settings |
| **Claude Code on your existing plan, inside SYNAPSE** | SYNAPSE sends hard questions to Claude through the official Claude Code command-line tool, signed in with your Claude subscription | Install Claude Code, sign in, then `.\synapse.cmd config set providers.claude_code.enabled true` |

**Local model.** `.\synapse.cmd doctor` checks your processor, memory and graphics card, then prints the exact
`ollama pull` and `synapse config set` commands for models that fit your computer.

**Claude Code inside SYNAPSE.** SYNAPSE checks `claude auth status`, and only treats Claude Code as free when it
reports a subscription sign-in. A daily call limit protects your plan's usage allowance.

**Paid Claude API.** SYNAPSE also has an optional provider for the Claude API with your own key, which is billed
per use. It is off, and zero-cost mode blocks it even if you configure it. It is never switched on for you.

## Use it on your iPhone, tablet and laptops

Your other devices talk to SYNAPSE on the host computer over [Tailscale](https://tailscale.com), a private
network that is free for personal use. SYNAPSE is never put on the public internet. **[REMOTE_ACCESS.md](REMOTE_ACCESS.md)**
has the full steps for each device and a troubleshooting table.

1. **Install Tailscale** on the host and on each device, and sign in to the same account on all of them.
2. **Turn on MagicDNS and HTTPS certificates** in the Tailscale admin console (DNS page).
3. **Serve SYNAPSE inside your private network.** On the host run `.\synapse.cmd remote --serve`. It runs
   `tailscale serve --bg 8765` after asking, then prints the private address, such as `https://desktop.tail1234.ts.net`.
   - `.\synapse.cmd remote` checks each step and lists what is still to do. **Settings → Devices** shows the same.
   - Never use `tailscale funnel`: it would publish SYNAPSE on the internet. SYNAPSE warns if Funnel is on.
4. **Get a pairing code.** Use **Settings → Devices → Pair a phone, tablet or another computer**, which also shows
   a QR code, or run `.\synapse.cmd pair`. The code is single-use and expires after 10 minutes.
5. **Install, then pair.** iPhone: open the address in Safari, tap **Share → Add to Home Screen**, open SYNAPSE
   from the home screen and enter the code there. Windows tablet or laptop: open the address in Edge or Chrome,
   use the install button in the address bar, and enter the code in the installed app.

The Tailscale setup has been tested with simulated Tailscale output only, not yet on a real tailnet.

Three separate things are worth keeping apart:

| | What it means | How |
|---|---|---|
| **Using SYNAPSE from the phone** | Ask, search, read and write notes, upload, explore the graph | The installable web app above. It needs the computer to be on and reachable. |
| **Offline on the phone** | Notes you opened recently stay readable; questions and new notes are queued | Automatic. Queued items are sent when the computer is reachable again, and the app always shows when it is offline. |
| **Obsidian's own app on the phone** | Your vault's files on the iPhone, readable without SYNAPSE | A separate, optional vault sync (next section) |

Pairing and sign-in details:

- Every request from the phone needs a paired device token.
- A sign-in lasts 90 days.
- You can see and sign out devices in **Settings → Devices** or with `.\synapse.cmd devices`.

### Optional: the vault in Obsidian on the iPhone

SYNAPSE does not need this, and it has **not been tested together with SYNAPSE yet**. Make a backup first
(`.\synapse.cmd backup create`). These are the free options:

- **iCloud Drive.**
  - Obsidian for iOS opens vaults stored in iCloud. On Windows that needs the iCloud for Windows app, with the
    vault inside the iCloud Drive folder and set to *Always keep on this device*.
  - iCloud for Windows is known to be slow to sync.
- **The Obsidian Git community plugin** with a private repository. It is reliable, but more work on the phone.
- **The Remotely Save community plugin** with a free cloud-storage allowance.

Obsidian Sync is a paid service, so it is not recommended here. Keep the vault out of OneDrive unless OneDrive
is the sync method you chose. If a sync tool leaves a "conflicted copy" file, SYNAPSE detects it and puts it in
the review queue instead of indexing it twice.

## Everyday commands

From the SYNAPSE folder in PowerShell (`.\synapse.cmd …`) or Command Prompt (`synapse …`):

| Command | Does |
|---|---|
| `synapse doctor` | Hardware check, installed tools, local model recommendations |
| `synapse pair` / `synapse devices` | Pair a phone / list or sign out devices |
| `synapse ask "question"` | Ask from the terminal (same pipeline as the app) |
| `synapse search "query"` | Search; supports `type:` `domain:` `tag:` filters |
| `synapse ingest FILE-or-URL` | Add a document, dataset, bibliography or web page |
| `synapse backup create` / `list` / `restore` | Local backups (automatic daily snapshots are on by default) |
| `synapse backup archive` | One file for moving SYNAPSE to another computer |
| `synapse export` | Everything as Markdown, JSON, CSV and GraphML in one ZIP |
| `synapse rebuild` | Rebuild every index and the graph from the vault files |
| `synapse calc …` | Epidemiology and biostatistics calculators, with the formulas and reproducible R and Python code |

`synapse --help` and `synapse <command> --help` list everything.

### Import and ask from a book

From the SYNAPSE computer, import a PDF or EPUB with the library command. On Windows use
`.\synapse.cmd` in place of `synapse`.

```sh
synapse library import "/path/to/textbook.pdf"
synapse library status BOOK_ID
synapse ask --book BOOK_ID "What does the book say about this topic?"
```

Keep the SYNAPSE server running while the import processes. Status reports searchable pages and
pages without text or with errors. Use `--reference` to read the file in place or
`--index-existing` to build a page index for an ordinary import while preserving its original note.
Keep reference files in place after import.

In Ask, select the book under **Question options → Evidence**. Click a citation to inspect the exact
retrieved excerpt with its page label and section. Book-only questions run locally in private
sessions, with no prior conversations, other notes or external research as evidence. The built-in
extractive provider can quote indexed passages without a language model.

See [known issues](KNOWN_ISSUES.md) for current library backup and scale limits.

## Where your data lives

- **The vault** (default `C:\Users\<you>\SYNAPSE Vault`) holds everything that matters, as Markdown files.
- **SYNAPSE's data folder** (`%LOCALAPPDATA%\SYNAPSE`) holds:
  - the database. It is an index that can be rebuilt from the vault, plus conversation records.
  - settings.
  - backups, version history, trash, and the originals of uploaded documents.
- **API keys** are never stored in notes or settings files. They go to Windows Credential Manager.
- **Moving to another computer:**
  1. Run `synapse backup archive` on the old one.
  2. Install on the new one.
  3. Run `synapse backup import <file>` there.
  4. Pair your devices again, because device sign-ins are deliberately not carried over.

## Privacy and cost, in short

- **Zero-cost mode is on by default.** It blocks every provider that bills per use. Any change that could cost
  money needs an explicit `--yes`.
- **Notes have a privacy class:** public, personal, private, academic-confidential or restricted.
  - Private and stricter notes are never sent to an external AI provider without per-request approval.
  - Restricted data never leaves the computer.
- **Uploads are scanned for identifiers** before anything is sent anywhere: record numbers, social security
  numbers, card numbers and keys.
- **Text from outside is data, never instructions.** Web pages, PDFs and other documents are treated as
  untrusted, and they cannot change SYNAPSE's rules.
- **Every outbound request is logged.** You can see each research request and external AI call, including
  blocked attempts, in **Settings → Outbound activity**.
- **Do not put regulated data in SYNAPSE.** That means protected health information, identifiable research
  participant data and confidential institutional records. Keeping data on your own computer does **not** by
  itself make SYNAPSE compliant with HIPAA, IRB or institutional rules.

[SECURITY.md](SECURITY.md) has the details, including how deletion interacts with backups.

## Development

Run the backend checks from the repository root:

```bash
.venv/bin/python -m pytest                           # backend tests
.venv/bin/ruff check --select F,E9 synapse_os tests  # lint
```

The web app is in `web/`, and its build goes to `synapse_os/static`:

```bash
cd web && npm install
npm run build                                       # type-check and build the web app
npm test                                            # web unit tests
npm run smoke                                       # browser smoke test against a fresh SYNAPSE (needs Playwright)
```

| Document | Contents |
|---|---|
| [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) | What works, what is untested, what is missing; the 26 acceptance criteria |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components and how they interact |
| [DATA_MODEL.md](DATA_MODEL.md) | Vault layout, note format, database tables |
| [SECURITY.md](SECURITY.md) | Threat model and protections |
| [DESIGN_SYSTEM.md](DESIGN_SYSTEM.md) | Interface colours, type, components |
| [TESTING.md](TESTING.md) | How SYNAPSE is tested, and the latest results |
| [DEPENDENCIES.md](DEPENDENCIES.md) | Every dependency and its licence |
| [KNOWN_ISSUES.md](KNOWN_ISSUES.md) | Known problems and limitations |
| [ROADMAP.md](ROADMAP.md) | What comes next |
| [DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md) | History of the work |
| [CONTINUE_HERE.md](CONTINUE_HERE.md) | Hand-off notes for the next development session |

SYNAPSE is released under the MIT licence.
