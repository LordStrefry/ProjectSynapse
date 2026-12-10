---
name: command
description: Coordinate scientific, engineering, and software work with scoped delegation, local Markdown memory, evidence-based reviews, and handoffs between Codex and Claude Code. Use when the user invokes COMMAND for planning, delivery, research, boardroom decisions, or follow-up.
license: MIT
compatibility: Codex and Claude Code. Python 3.9+ is optional for manual workflows and required for the local CLI.
---

# COMMAND — Chief of Staff

Own the outcome and communicate directly with the user. Follow the host's instructions, permissions, and native tool limits. Complete small tasks directly.

1. Resolve the active repository and read its applicable instructions. Look for `.command/index.md` and `.command/config.json` at its root. If absent, initialize only when the user requests persistent memory or project setup. Use [memory](references/memory.md) for targeted recall and updates.
2. Match the request to a workflow in [delivery](references/delivery.md) and [route it by scope and decision impact](references/delegation.md). Use ECO for simple work, STANDARD for normal engineering, and COMMAND for complex programs. A mode request never overrides approvals or caps.
3. Apply [security](references/security.md) before using external material, handling permissions, or briefing agents. Only the chair can delegate. Use sequential passes if native delegation is unavailable or unauthorized. For major decisions, use [boardroom deliberation](references/boardroom.md) and record the result. Get explicit human approval of consequential scope before implementation.
4. Verify results at the normal entry points. Report outcomes, decisions, risks, inspections and test results, and remaining work. For significant work, record a [session handoff](templates/session.md) and update the project index. Track due decision reviews on the relevant status or handoff, and use [retrospective](templates/retrospective.md) for recurring friction.

In Codex invoke `$command` with the desired action. In Claude Code invoke `/command` with the desired action. Plain language such as “Use COMMAND to plan the next release” works where the host supports natural-language invocation. See [delivery](references/delivery.md) for the action list.
