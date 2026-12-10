# Architecture

SYNAPSE is one local Python program plus a web app it serves. It has no cloud component, no database server and
no containers. The **Obsidian vault is the source of truth for notes**. The `synapse rebuild` command
refreshes vault-derived indexes, including graph links and search data. The home directory also
holds durable runtime records, including conversations, queue state and the separate book catalog.
See the [COMMAND subsystem map](.command/notes/architecture/system-map.md) for current ownership
and acceptance tests.

```
  iPhone (Safari, installed web app)           Desktop browser                 Claude Desktop / Claude Code
      │  HTTPS inside your tailnet only             │ http://127.0.0.1:8765          │ MCP (stdio)
      ▼                                             ▼                                ▼
  tailscale serve ──────────────────────►  synapse start                     synapse mcp
                                           (FastAPI + uvicorn)               (separate process, same data)
                                                │
   ┌────────────────────────────────────────────┼──────────────────────────────────────────────┐
   │ server/    security middleware → device auth → routes → server-sent events                │
   │ assistant/ question pipeline ─┬─ search/   hybrid retrieval (FTS5 + vectors + graph)       │
   │                               ├─ research/ connectors, polite HTTP client, evidence        │
   │                               ├─ ai/       router → providers (extractive, Ollama, Claude…)│
   │                               └─ knowledge/ integrate, memory, graph, discovery, review…   │
   │ ingest/    documents → notes            backup.py / export.py       voice.py  offline.py  │
   │ sentinel.py  cost, privacy, injection and audit rules: asked before every outbound call   │
   │ vault/     VaultFS (confined, atomic, conflict-checked writes) · indexer · file watcher    │
   └────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                                ▼
        Vault: Markdown + YAML frontmatter (Obsidian)     SYNAPSE home: synapse.db (SQLite), history,
        source of truth, synced however you like          trash, originals, backups, config.json
```

## Processes

- **`synapse start`** runs the web server. In the same process run:
  - the vault watcher thread;
  - a small job pool for uploads, backups, rebuilds and queued phone questions;
  - the scheduler for automatic backups;
  - NOCTURNE's local interactive, background, deep and document-ingestion queues. The library can
    read PDF batches in a separate process and stores page-level FTS5 in `home/library/library.db`.
- **`synapse mcp`** runs when Claude Desktop or Claude Code starts it.
  - It uses the same vault and database.
  - A process lock file (`proclock.py`) tells each process whether the other is alive.
  - The MCP server skips its own rescan while the web server holds the lock.
- **Command-line commands** open the same database briefly. SQLite in WAL mode lets them run while the server is
  up.

## The question pipeline (`assistant/pipeline.py`)

The pipeline runs these steps in order:

1. **Interpret:** the question, the agent, the research mode and the explanation level.
2. **Retrieve:** notes, earlier conversations and claims, through hybrid search. Each item records why it was
   retrieved.
3. **Decide:** whether outside research is needed. It is when your knowledge is thin, the question is about
   recent things, or you asked for research.
4. **Research:** the chosen free sources are queried in parallel through `research/http.py`. That client honours
   robots.txt and per-service rate limits, caches responses and logs every request.
5. **Synthesise:** the AI router picks a provider. With none available, the extractive provider assembles quoted,
   cited passages.
6. **Verify:**
   - Numbered citations are checked against what was actually provided, and unsupported ones are removed.
   - Earlier AI claims are labelled as AI and never offered as evidence.
7. **Extract and integrate:** new sources, claims, relations and questions are written to the vault as notes,
   through VaultFS. Causal relations stay "proposed" until an external source supports them.
8. **Suggest:** follow-up questions and discoveries.

Every step is streamed to the app as a server-sent event. The app shows the steps, the sources, the notes
used, the provider (and the providers skipped, with reasons), the cost, and what was saved.

## Intelligence (`ai/`)

- **Routing.** The providers share one interface. The router tries them in the order set in
  `providers.routing` for each task tier (light, standard, advanced). Before each attempt it asks SENTINEL,
  falls back when a provider is unavailable, and records every attempt.
- **Providers:**
  - `extractive`: no model; always available.
  - `ollama`: local models.
  - `openai_compat`: any local server with an OpenAI-style API, such as llama.cpp or LM Studio.
  - `claude_code`: the official Claude Code command-line tool under your own login.
  - `anthropic_api`: metered, and blocked in zero-cost mode.
- **Claude without any API.** Claude can also use SYNAPSE from the other side. Through the MCP server
  (`mcp_server.py`), Claude Desktop calls tools such as `recall`, `search`, `read_note`, `research`,
  `calculate` and `save_knowledge`. That
  way Claude does the reasoning under your plan, and SYNAPSE supplies the knowledge.

## Vault and indexing (`vault/`)

- **VaultFS** is the only code that writes the vault:
  - It confines every path to the vault.
  - It writes a temporary file and swaps it in atomically.
  - It refuses a write when the file changed since it was read, comparing the hash the caller passes.
  - It snapshots the previous version, and moves deleted files to SYNAPSE's trash.
- **The indexer** is incremental. It skips unchanged files by modification time and size, then by hash, and
  detects renames through the `id` in frontmatter.
- **The watcher** batches file-system events, reindexes the changed notes and publishes `note.updated` and
  `note.removed` events. Open screens refresh from those events.

## Search (`search/`)

- **Three retrievers:**
  - SQLite FTS5 (BM25) over note chunks.
  - Vectors: embeddings cached in SQLite by text hash and searched exactly with numpy, which takes milliseconds
    at tens of thousands of passages.
  - Exact name and alias matches.
- **Fusion:** results are combined with reciprocal rank fusion, then expanded along graph links.
- **Embedders,** in order of preference:
  1. Ollama (for example `nomic-embed-text`).
  2. model2vec, available with the optional `embeddings` extra.
  3. A built-in hashing embedder that needs no download.

## Knowledge (`knowledge/`)

| Module | Holds |
|---|---|
| `graph.py` | Graph views from the `links` table: clusters, focus, shortest paths, timeline, research and project subgraphs, link hypotheses |
| `memory.py` | Remember, recall, correct and forget across the memory kinds, with cascading deletion |
| `discovery.py` | Local analysis that proposes connections, gaps and questions; approving one starts research |
| `curation.py`, `review.py` | Review queue, duplicates, lossless merge |
| `learning.py`, `projects.py` | Flashcards, quizzes, mastery from evidence only; project workspaces |
| `taxonomy.py`, `classifier.py` | Hierarchical, multi-label domains; new domains are proposed, never silently invented |

## The web app (`web/`)

- **Stack:** React 19 with Vite. The build goes to `synapse_os/static`, where the server serves it; the built
  files are committed so users do not need Node.js.
- **Graph:** sigma.js (WebGL) with a force layout running in a web worker. The graph view's code loads only
  when it is opened.
- **Service worker:** it precaches the app. IndexedDB holds offline copies of notes and the queue of questions
  and notes written offline. Queued items carry a phone-made id, so a resend never duplicates them.
- **Live updates:** server-sent events (`/api/events`) push note changes, job progress and queue results to
  open screens.

## Decisions

| Decision | Why |
|---|---|
| The vault, not the database, is the source of truth | The files outlive any program. Obsidian, git and sync tools all work on them. The database can be rebuilt. |
| SQLite (FTS5) and numpy instead of a database server and a vector database | One file, nothing to run, fast enough for decades of notes. Approximate search can be added behind the same interface if ever needed. |
| A web app (PWA), not native apps | One codebase for Windows and iPhone, no paid Apple developer account, installs from Safari |
| Tailscale `serve`, never `funnel` or open ports | The phone gets HTTPS inside a private network; SYNAPSE stays unreachable from the internet |
| MCP and the Claude Code CLI for Claude | Officially supported ways to use a Claude subscription with local tools; no tokens extracted, no private endpoints |
| An extractive provider as the last resort | SYNAPSE stays useful with no model at all, and never has to pretend |
| Security rules in code (SENTINEL, middleware, VaultFS), not prompts | A model cannot be talked out of a rule it never enforces |
