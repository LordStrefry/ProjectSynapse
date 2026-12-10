# Roadmap

Ordered by what makes SYNAPSE most useful soonest. "Prototype" is where things stand now (see
IMPLEMENTATION_STATUS.md).

## Next: make the prototype real on your machines

1. **First run on Windows.**
   - Run `Install SYNAPSE.cmd` and `Start SYNAPSE.cmd`, then `npm run smoke` with `SYNAPSE_PYTHON` pointing at the
     Windows environment.
   - Fix whatever Windows turns up: paths, the file watcher, antivirus locks, console encoding.
2. **A real model in the loop.**
   - Install Ollama and pick a model with `synapse doctor`.
   - Check written answers, relation extraction, classification and agent analyses on your own questions.
   - Tune the prompts, and record which models work on your hardware.
3. **The iPhone over Tailscale.**
   - `tailscale serve`, pairing, Add to Home Screen.
   - Offline reading, the queue, voice through the keyboard's dictation.
4. **Claude on your plan.** Connect Claude Desktop with `synapse mcp --config`, and try the Claude Code provider
   with its daily cap.

## Then: finish the interface for what the backend already does

- Review queue, duplicates and merge, trash and restore.
- Memory: see, correct and forget memories; personal profile.
- A correction button that keeps the old claim and writes the Reflection Log.
- Projects, learning (flashcards, quizzes, study paths) and the calculators.
- The other graph modes the API supports: connection paths, timeline, research, project and discovery views.
  Then an optional 3D view.
- Backups: restore from the app; passphrase-encrypted archives.

## Later

- **Research:** Zotero import and sync; publication monitoring and research digests, run only when you approve
  them.
- **Voice:** better voice conversation (streaming replies, Piper voices) and voice notes.
- **Tasks:** calendar and task integration.
- **Hosting:** a dedicated home-server mode, for an always-on machine if you ever have one.
- **Analysis:** larger local models, scientific visualisation and data analysis workflows.
- **Collaboration:** shared research with others, which needs a separate security design.

## Not planned

- Anything that needs a paid service to work.
- Automating Claude's private endpoints, or reusing its sign-in tokens.
- Continuous research without your approval.
