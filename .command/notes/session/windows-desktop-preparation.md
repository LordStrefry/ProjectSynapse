---
id: "session/windows-desktop-preparation"
kind: "session"
status: "completed"
created: "2026-12-10T22:51:46+00:00"
---

# Prepare the first Windows desktop deployment

## Requested outcome

Prepare the first Windows desktop development release from application commit
`e98e2019f3b15ea413637b846c4c25fe805f31bd`. Preserve COMMAND, require approval before remote
publication, and leave additional features out of the milestone.

## Completed work and files

Added the [desktop deployment runbook](../../../docs/WINDOWS_DESKTOP_DEPLOYMENT.md), the
[Windows acceptance record](../task/windows-desktop-validation.md), and the
[transfer decision](../decision/windows-release-transfer.md). The runbook covers fresh install,
cold copies for upgrade, loopback startup, installed Ollama tags and GPU checking, the real
OpenStax import, claim-by-claim acceptance, troubleshooting, and rollback.

COMMAND used independent architecture and QA assessments and a separate critic. The critic sent a
finding before hitting its usage limit. No runtime code or Windows launchers were changed.

## Observed validation

- Archived `e98e201` and installed its Python package in a fresh Linux Python 3.12.14 environment
  from the local dependency cache. The installed CLI reported 0.1.0, initialized a scratch home,
  and returned an empty library status for it. Windows pip resolution is pending.
- Copied a v0.1 schema 6 home and a seeded vault, rebound the copy, and opened it with the package.
  The copy advanced to schema 9 and passed SQLite integrity. The note bytes were identical.
  The candidate served its packaged interface and health on loopback. Hashes of the original home
  and vault matched before rollback. The previous server reopened its own schema 6 home.
- An isolated packaged server and CLI imported a generated 60-page PDF with zero failed pages. A book-only extractive answer quoted the expected passage at printed p. 39 (PDF page 43).
- The source ZIP passed its CRC check. All five ASCII launchers retained CRLF, the compiled
  asset references resolved, and the COMMAND memory and both skill bundles were included.
- Prior validation at the identical application revision reported 560 backend passes, 39 skips,
  40 web passes and 19 Chromium smoke checks. The present preparation does not extend that to
  actual Windows PowerShell or the desktop hardware.

## Remaining gates

The desktop has yet to run the install, data-isolation check, RTX 4080 offload check, real 383 MB
OpenStax import and Ollama response with claim-by-claim citation review. Rollback was rehearsed on
Linux and is still pending on Windows. The branch and archive are staged locally. Any remote
push or publication requires the owner's direct approval.
