# Data model

## The vault

The default vault is `C:\Users\<you>\SYNAPSE Vault`. Folders are numbered so they sort the same everywhere.
A note lives in one folder, by type, and belongs to any number of disciplines through its frontmatter, never
through copies.

| Folder | Contents |
|---|---|
| `00 - Command Center` | Dashboards and indexes SYNAPSE regenerates (type `system`) |
| `01 - Knowledge` | Concepts, entities, procedures, and hand-written notes without a type |
| `02 - Research` (`Analyses/`) | Research sessions; saved calculations with inputs, method and code |
| `03 - Sources` | Papers, preprints, guidance, web pages, ingested documents |
| `04 - Conversations` (`YYYY/`) | Conversations worth keeping (episodic memory) |
| `05 - Projects` | Project workspaces |
| `06 - Academic` (`Flashcards/`) | Courses, flashcard decks |
| `07 - Personal` | `Profile.md`: personal memory, written only with your permission |
| `08 - Career` | Career notes |
| `09 - Discovery` | Open questions and hypotheses |
| `10 - Maps of Content` | Maps of content |
| `11 - Templates` | Note templates |
| `12 - Attachments` | Files referenced by notes |
| `13 - Review Queue` | Readable summaries of items awaiting your decision |
| `14 - Archive` | Notes you retired |
| `99 - System` | `vault.json` (vault id and format version) |

### Note format

Frontmatter is YAML. Only `title` is needed: SYNAPSE adds an `id` to notes it creates and keeps any field it
does not know about. A source note, for example:

```yaml
---
id: src_d7q95sc7zq            # stable id; renames and moves are tracked through it
type: source                  # concept | entity | procedure | analysis | question | hypothesis | source |
                              # document | conversation | research | project | personal | moc | deck | course | system | note
title: Bordoloi 2024 - Harnessing Wolbachia to Reduce Dengue Transmission - a Review
aliases: []
authors: [Smita Bordoloi, Siraj Ahmed Khan]
year: 2024
doi: 10.55446/ije.2024.1527
url: https://doi.org/10.55446/ije.2024.1527
study_design: narrative-review   # what kind of evidence (see EVIDENCE_LEVELS in schema.py)
design_basis: the title calls it a review
provider: openalex               # where the record was retrieved
retrieved: '2026-12-10T13:34:03Z'
domain: virology                # primary discipline
domains: [virology, mathematical-modeling]
tags: [type/source, domain/life-sciences/virology]
status: source-supported        # verification status, see below
privacy: public                 # public | personal | private | academic-confidential | restricted
created: '2026-12-10T13:34:03Z'
updated: '2026-12-10T13:34:03Z'
synapse: 1                      # note format version
---
```

Relationships are list items in the note body, readable in Obsidian:

```markdown
## Relationships
- causes:: [[Severe Dengue]]
- associated_with:: [[Secondary Infection]]
```

- **The relation vocabulary is fixed in `schema.py`.** It includes causes, contributes_to, prevents, treats,
  increases_risk_of, inhibits, activates, transmitted_by, supports, contradicts, associated_with, part_of,
  prerequisite_for, application_of, derived_from, investigated_by, discovered_through, relevant_to, related_to
  and mentions.
- **Statistical association is not causation.** `associated_with` means a statistical association and is
  explicitly non-causal.
- **Causal and mechanistic relations start out proposed.** A relation such as `causes`, `prevents`, `inhibits`
  or `activates` is "proposed" until an external source supports it.
- **Inline fields** such as `[status:: source-supported]` attach metadata to a single line.

### Verification statuses

| Status | Meaning |
|---|---|
| `user-verified` | You checked it against the sources |
| `source-supported` | Supported by at least one retrieved, verifiable external source |
| `source-excerpt` | A verbatim excerpt from a retrieved source |
| `user-asserted` | Your own statement or opinion |
| `computed` | Calculated deterministically from stated inputs |
| `ai-generated` | Written by a model and not independently verified |
| `unverified` | Not yet checked |
| `disputed` | Conflicting evidence exists; both sides are kept |
| `outdated` | Superseded, and kept for history |
| `retracted-source` | Relies on a retracted source |

Study designs, with their evidence rank, are listed in `schema.py` (`EVIDENCE_LEVELS`). They run from
meta-analysis and systematic review down to expert opinion and web pages. Each source records `design_basis`,
so you can see why it got its label.

## SYNAPSE's data folder

The data folder is `%LOCALAPPDATA%\SYNAPSE` on Windows. You can override it with `--home` or `SYNAPSE_HOME`.

| Path | Contents |
|---|---|
| `config.json` | Settings (never secrets) |
| `synapse.db` | SQLite database (WAL mode) |
| `history/` | Earlier versions of notes, taken before every overwrite |
| `trash/` | Deleted notes, kept for `vault.trash_days`; restore with `synapse trash` |
| `originals/` | Original uploaded files, kept outside the vault |
| `backups/` | Content-addressed snapshots (see SECURITY.md for retention and deletion) |
| `exports/`, `uploads/`, `audio/`, `cache/`, `logs/` | Working folders |

## Database tables

Schema changes are numbered SQL migrations in `synapse_os/db/migrations/` (currently `0001`–`0006`). They are
applied on start, and the version is stored in `meta`.

**Derived from the vault** (rebuilt by `synapse rebuild`):

| Table | Contents |
|---|---|
| `notes`, `note_names` | One row per note; titles and aliases for link resolution |
| `chunks`, `notes_fts` | Passages and their full-text index |
| `links` | Wikilinks and typed relations, with direction, status (accepted or proposed), confidence and provenance |
| `claims`, `claims_fts` | Claims with verification status and sources |
| `memories`, `memories_fts` | The memory index over episodic, semantic, procedural, personal and reflective notes |
| `questions`, `tasks`, `projects`, `flashcards`, `managed_hashes` | Parsed from notes |

**Only in the database** (included in backups):

| Table | Contents |
|---|---|
| `conversations`, `messages`, `messages_fts` | Conversation records; private conversations are never stored |
| `research_sessions`, `sources` | What was searched and retrieved |
| `discoveries`, `interest_weights` | Suggestions and your feedback on them |
| `review_items` | The review queue |
| `learning_events`, `quizzes` | Quiz results: the only evidence used for mastery |
| `ingested_files` | Uploaded files, keyed by content hash |
| `transmissions`, `provider_usage`, `audit_log` | Outbound requests, AI usage and cost ledger, security-relevant actions |
| `offline_queue`, `jobs` | Phone queue results; background jobs |
| `layout_positions`, `ui_state` | Graph layout and interface preferences |

**Not in backups:**

| Table | Contents |
|---|---|
| `embedding_cache`, `http_cache` | Recomputable caches |
| `devices`, `pairing_codes` | Sign-ins; deliberately not restored |

## Export formats

`synapse export` (or **Settings → Export everything**) writes one ZIP:

- `markdown/`: the notes;
- `json/`: notes, relations, claims, sources, memories, questions, tasks and conversations;
- `csv/`: notes, relations, claims and sources;
- `graph/knowledge.graphml`, which opens in Gephi, Cytoscape and yEd;
- `manifest.json`, describing the export.

Restricted notes are left out unless you ask for them.
