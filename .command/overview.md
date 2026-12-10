# Project SYNAPSE

**Scientia Ante Omnia — Knowledge Above All.** Build a local-first scientific knowledge system whose
answers can be traced to evidence and whose data remains portable and recoverable.

- **Owner:** the project owner has final authority over roadmap, risk, spending and release.
  COMMAND acts as Chief of Staff for development and reports outcomes and decisions to the owner.
- **Release baseline:** `main` at `602046121023e8975ccabf6cc67182a9990d9a97` matches the supplied
  v0.1 ZIP. **Integration base:** `develop` at `c602b365946ef7b66fcf44bcf0bcd76150a13380` contains
  Claude’s `cbe7b07` and later library work. `520c60e` adds the Codex audit.
- **Boundaries:** this Obsidian-compatible development vault is `.command/` in the repository.
  Application homes and scientific vaults belong outside it. Keep public-repository records sanitized.
- **Active work:** [V0.2 roadmap and release gates](notes/task/v0-2-roadmap.md)
- **Architecture:** [system and ownership map](notes/architecture/system-map.md)
- **Skills:** [review and registry](../SKILLS.md)
- **Validation:** [commands, runs and limitations](notes/testing/baseline-validation.md)
- **Active release gate:** [Windows desktop acceptance](notes/task/windows-desktop-validation.md)
- **Next session:** [Windows desktop release preparation](notes/session/windows-desktop-preparation.md)
- **Knowledge Atlas:** [Relationship inspector handoff](notes/session/knowledge-atlas.md)
- **Textbook workflow:** [Local import and passage citations](notes/session/textbook-citations.md)
- **COMMAND update:** [boardroom and decision tracking handoff](notes/session/command-upstream-update.md)

## Operating COMMAND

The current portable bundle is COMMAND `918a287`. Start with
[approved executive context](executive-context.md) on consequential work and review due decisions
using `decisions --state due`.

Both harnesses use this same index. The checkout contains a project-scoped bundle at
`.agents/skills/command` for Codex and `.claude/skills/command` for Claude Code. Use
`$command status` or `/command status` after discovery, or run the local helper directly.

```sh
python .agents/skills/command/scripts/command.py --root . status
python .agents/skills/command/scripts/command.py --root . check
python .agents/skills/command/scripts/command.py --root . new session short-slug "Session handoff"
```

Use `python3` where needed and the equivalent `.claude/skills/.../command.py` path in Claude Code.
Open `.command` as a development vault in Obsidian. Relative links to app source outside that vault
are also readable from the Git checkout. Check code before relying on historical notes.
