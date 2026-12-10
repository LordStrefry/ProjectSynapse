# SYNAPSE skill registry

Reviewed December 10, 2026 against SYNAPSE `c602b36` and the COMMAND integration. Upstream links
pin the reviewed snapshots. The review covered relevant skill instructions, license and dependency
declarations, and selected executable helpers and tests. It did not execute the external candidates,
contact their research providers, or audit every skill in each collection.

## Integrated development skills

| Skill | Source and purpose | Dependencies and boundaries | Status and validation |
| --- | --- | --- | --- |
| COMMAND | [LordStrefry/Command at 918a287](https://github.com/LordStrefry/Command/tree/918a2875c929f5c3f91ceb3fe4ee0856ff67bef8), MIT. Project planning, scoped review, decision tracking, handoffs, and persistent development memory. | Markdown and optional Python 3.9+ standard-library helper. Uses the harness for authorized dispatch. Development memory lives in `.command/`; the application and scientific vault do not load it. | Integrated in `.agents/skills/command/` and `.claude/skills/command/`. Upstream unit tests passed 11/11. Both helpers validated the same memory and exercised exact-scope decisions. [Integration handoff](.command/notes/session/command-upstream-update.md). |

## Reviewed candidates

**Development reference** means the method can guide contributors. **Native candidate** means
adapt the method through SYNAPSE's maintained interfaces. Each suggested check below is an acceptance
test for future adoption. It does not report an external tool pass.

| Candidate and pinned source | Fit and disposition | License, requirements and boundaries | Acceptance check before adoption |
| --- | --- | --- | --- |
| [Obsidian Skills](https://github.com/obsidianmd/obsidian-skills/tree/9c9560a870fd490b0e1a847f2c8401a50e2d931d) | **Development reference.** Use Obsidian Markdown, properties and stable links for the shared wiki and vault compatibility tests. **Native candidate:** optional JSON Canvas export from the existing graph. Defer Bases views until property round trips are proven. | MIT. Markdown and JSON Canvas are format guidance. Bases needs the corresponding Obsidian feature. The desktop CLI expects a running Obsidian instance and can execute privileged app actions. Keep CLI write access outside SYNAPSE's runtime path. | Preserve stable IDs, links, aliases and unknown properties across safe edits and rebuild. Validate exported Canvas IDs and edges, then open the fixture in Obsidian. |
| [Superpowers](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7) | **Development reference.** Use narrow failure reproduction, a regression test and fresh verification evidence. COMMAND remains the workflow and delegation authority. | MIT. The workflows are text; the plugin adds host-specific bootstrapping and session hooks. Avoid implicit hook installation or competing delegation instructions. | Reproduce a user-facing defect, run its regression and record actual outputs in the COMMAND handoff. |
| [Anthropic Skills](https://github.com/anthropics/skills/tree/c82f95bc9d46711013adb11f692bcd915f559ce0) | **Development reference.** The webapp-testing smoke pattern suits SYNAPSE's local PWA. PDF examples can inform fixture coverage. Existing Node Playwright and the Python PDF worker already cover those entry points. | Skills have individual licenses. Reviewed webapp-testing and PDF copies specify Apache-2.0 at this revision. Browser tooling needs Chromium/Playwright; the helper launches subprocesses. PDF tooling varies by operation. Avoid adding a second browser stack or a parallel PDF pipeline. | Exercise signed-in temporary-vault flows, compare browser and server errors, and verify generated PDF fixtures through the normal importer. |
| [K-Dense Scientific Agent Skills](https://github.com/k-dense-ai/scientific-agent-skills/tree/06ce43d059369d7e1d7c3dad9f9df57c120f9368) | **Native candidate.** Use the paper-lookup contract for provider-specific response checks, provenance, and explicit partial availability. Consider DataCite or Unpaywall after a demonstrated gap in existing ERU coverage. | MIT at repository root; check individual skill and upstream data terms. Reviewed paper-lookup lists Python 3.11+ stdlib helpers, curl and network. Several providers have credential and quota differences. Prefer existing ERU transport and optional provider configuration. Bulk installation would import unrelated tools. | Use recorded cases for bad HTTP-200 bodies, metadata-only results, retractions, throttling and outages. Confirm a low-volume live check separately before advertising support. |
| [Wentor knowledge graph skills](https://github.com/wentorai/research-plugins/tree/bf44b3cd617fa94c8a1b254c5d1987142ca3d631/skills/tools/knowledge-graph) | **Native candidate.** Reuse typed links, explicit qualifiers and candidate entity resolution within the existing SQLite and NetworkX graph. Distinguish a paper citation link from a supported scientific relationship. | MIT. Guide examples include NetworkX, spaCy, Neo4j and remote-model extraction. Repository tooling targets Node 22.6+ and OpenClaw. Keep the guides as design references. The pilot can use current storage, on-device routing and human review. | Verify near-name disambiguation, stable IDs, well-typed relationships, provenance on edges and reversible merge. Render the accepted graph in the existing sigma interface. |
| [Arkan Deep Research](https://github.com/arkan/skills/tree/fbeb99affa1d7b8cf3f5b1504ff60e5b25b18a05/skills/deep-research) | **Native candidate.** Adapt the source → quote → claim record and report completeness checks within CORTEX and NOCTURNE. Keep the lexical overlap helper as a candidate-ranking example only. | The bundled README states MIT and credits an upstream project. Verify per-file redistribution terms before copying. Core Python 3.9+ stdlib; optional search CLI/providers need keys, and PDF generation can require WeasyPrint. Avoid a second JSONL research store, broad outbound search defaults and arbitrary helper execution. | Recover a bounded report after restart. Demonstrate that contradictory and poorly matched statements remain flagged with their exact evidence. |
| [Kalaris citation verification](https://github.com/kalarislabs/research-agent-skills/tree/b918146089702c5aff790769d86f83a5db5feade/skills/citation-verification) | **Native candidate.** Strengthen ERU metadata and retraction checks. Keep identifier existence, bibliographic match, content access and claim support as distinct states. | MIT. Python 3.9+ stdlib, direct network to Crossref, DataCite, OpenAlex and arXiv. The script's network behavior and evidence model differ from SYNAPSE's. Use the established transport and privacy boundary. A failed retraction lookup remains unknown. | Verify a wrong title with valid DOI, an unavailable provider, a retracted record and a valid record whose text fails to support the claim. |
| [Vercel agent-browser](https://github.com/vercel-labs/agent-browser/tree/41afa9d2075f7e1bc14e39c6f9109366ae0bfd7e) | **Development candidate, deferred.** Useful accessibility snapshots and exploratory QA. Existing Playwright remains the repeatable regression runner. | Apache-2.0. Native Rust CLI, browser and local daemon. Source builds require Rust, Node 24+ and pnpm 11+. Cookies, shell-backed actions and attachment to existing profiles broaden access. An approved trial would use a disposable profile, loopback app and synthetic vault. | Compare accessibility, start-up overhead and reproducibility with current Chromium smoke checks in an isolated environment. |
| [Awesome Muse GraphRAG](https://github.com/aicodedecode/awesome-muse-skills/blob/0101241a67839a482b38435fa5eb420551de5859/skills/graphrag/SKILL.md) | **Native experiment, deferred.** Start with small graph-neighborhood expansion over accepted edges, then judge if community summaries improve corpus-level answers. | Repository root MIT; inspect rights separately for imported material. The reviewed skill is a Markdown methodology. LLM-per-chunk extraction and community summarization would add indexing, model and staleness costs. The first experiment needs no additional database or hosted model. | Compare keyword/semantic baseline and bounded graph traversal on held-out multi-hop queries. Record evidence recall, wrong-edge rate, latency, memory and graph rebuild cost. |

## Native implementation order

1. **Persistent memory.** Preserve VaultFS and the shared Markdown schemas. Test rename, round trip,
   restore and invalidation first. Keep verified sources, candidate knowledge, episodic memory and
   engineering memory traceable through their existing boundaries.
2. **Claim-level evidence.** Extend `cortex/{claims,service}.py` and `assistant/citations.py`; reuse
   `library/` for page identity. Test incorrect identifiers, negation, numerical disagreement, exact
   page provenance, and empty/offline outcomes. Reference integrity and claim support are separate.
3. **Entity resolution and categorization.** Use `knowledge/{graph,curation,taxonomy,classifier}.py`
   and stable IDs. Keep ambiguous associations pending review, with a distinct edge type for
   co-occurrence and explicit evidence for promoted relationships. Preserve Obsidian aliases on merge.
4. **Hybrid retrieval and graph.** Keep `search/service.py` and current FTS5 and optional embeddings.
   Benchmark keyword, vector and graph contributions against a fixed corpus before changing storage
   or introducing community summaries. Use the existing graph UI for evidence inspection.
5. **Scientific database adapters.** Add one supported records interface at a time inside
   `research/connectors.py`. Reuse `research/http.py` for local caching, per-host rate limits, bounded
   retries and request accounting. Use `ResearchResult.errors` and source events to preserve partial
   results and show unavailable providers. Verify provider licensing, quota behavior and no-network
   fallback independently.
6. **Execution and modularity.** Run candidate helpers only under review with a defined local
   fixture, host boundaries and explicit data access. Keep privilege and budget policy in
   SENTINEL and surrounding code. Extend existing unit, simulation, live opt-in and browser
   suites. Keep feature availability tied to checked evidence.

The reviewed external candidates remain references or proposals. Their presence in this registry
confers no runtime capability, credentials, approval, or network access.
