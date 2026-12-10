---
id: "decision/windows-release-transfer"
kind: "decision"
status: "proposed"
created: "2026-12-10T22:51:46+00:00"
---

# Windows development release transfer

## Decision question and recommendation

Prepare the `release/windows-desktop-dev` branch from `e98e201` with an isolated desktop runbook.
Stage a source archive with compiled assets, launchers and the shared COMMAND memory. Ship the
existing application behavior for the trial. Keep publishing gated on direct owner approval.

## Alternatives and review

- In-place replacement could open and migrate the prior database before the first startup.
- An isolated app folder alone is insufficient because the default home is shared.
- An isolated app, explicit candidate home and copied vault allow the old release to remain usable.
- A private local archive and a dedicated branch support transfer without a public release tag.

Architecture and QA specialists independently checked the installer, data paths, CRLF scripts, and
rollback procedure. The independent critic emphasized loopback Ollama still needs downloaded local
model weights, placement should be checked with `ollama ps`, and separate ports prevent browser
origin collisions. The critic supplied findings before hitting its usage limit.

## Authorization and follow-up

Owner authorized local preparation. Publication and pushing are pending. Recommended approval
scope if transfer through GitHub is selected: push only the prepared
`release/windows-desktop-dev` branch to `LordStrefry/ProjectSynapse`. The repository is public.
The Windows desktop acceptance test is tracked separately.
