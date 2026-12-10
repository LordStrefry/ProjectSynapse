---
id: "research/agent-skill-review"
kind: "research"
status: "active"
created: "2026-12-10T22:33:48+00:00"
---

# External agent skill review

## Findings

See the [skill registry](../../../SKILLS.md) for all nine pinned repositories, dependency and
license observations, risks, and adoption gates. COMMAND remains the integrated development skill.
The strongest product candidates are evidence-scoped citation checks, Obsidian format compatibility,
and stable entity identity on the existing graph. No external skill code was installed or executed.

## Evidence and open questions

The audit compared upstream sources and selected scripts at their recorded commits with the
current SYNAPSE source tree. Candidate provider and desktop workflows remain unverified in live use.

## ERU transport follow-up

Reused the existing SQLite cache, per-host intervals, timeout bounds and source error reporting.
Each actual retry now consumes the same outbound request budget as the first attempt. HTTP-date
and numeric retry hints are honored within the short wait allowance. A longer hint produces a
source error and leaves the other providers' results available. Existing cached responses still
skip the outbound budget.

Verification on Linux with recorded fixtures: `python -m pytest -ra tests/test_research.py
tests/test_nocturne.py` passed 57 tests, including numeric and HTTP-date hints, retry request
accounting and cache-hit behavior. Ruff passed. No live API requests were issued.
