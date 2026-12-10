"""The research report: a section in the task's note, written from the queue's own records.

Everything in it is counted or copied from what the task recorded (its sub-tasks, checkpoints, usage counters,
review items and gaps). No model writes it, so it cannot overstate what was done.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..util import truncate

log = logging.getLogger(__name__)

QUEUE_LABELS = {"interactive": "interactive", "background": "background learning", "deep": "deep research",
                "ingest": "document import"}
ORIGIN_LABELS = {"user": "you", "phone": "you (from your phone)", "gap": "SYNAPSE (a knowledge gap)",
                 "curriculum": "SYNAPSE (a curriculum)", "monitor": "SYNAPSE (monitoring)", "system": "SYNAPSE",
                 "subtask": "a parent task"}


def summary_line(checkpoint: dict, usage: dict, partial: str | None = None) -> str:
    parts = []
    if usage.get("sources_added"):
        parts.append(f"{usage['sources_added']} new source(s)")
    if usage.get("notes_created"):
        parts.append(f"{usage['notes_created']} new note(s)")
    if usage.get("claims_checked"):
        parts.append(f"{usage['claims_checked']} claim(s) checked")
    flags = len(checkpoint.get("flags") or [])
    if flags:
        parts.append(f"{flags} finding(s) for your review")
    if partial:
        parts.append(f"finished early ({partial})")
    return "; ".join(parts) or "nothing new was added"


def _link(app, note_id: str | None) -> str | None:
    if not note_id:
        return None
    try:
        row = app.notes.get_row(note_id)
    except LookupError:
        return None
    return f"[[{row['title']}]]"


def md_link(text: str, url: str | None) -> str:
    """A Markdown link to an outside address, with the text's brackets escaped (titles come from outside)."""
    text = re.sub(r"([\\\[\]])", r"\\\1", text or "")
    if url and re.fullmatch(r"https?://[^\s<>]+", url):
        return f"[{text}](<{url}>)"
    return text


def _totals(tasks: list[dict]) -> dict[str, float]:
    keys = ("requests", "model_calls", "sources_added", "notes_created", "claims_checked", "seconds")
    return {k: sum(float((t["usage"] or {}).get(k, 0) or 0) for t in tasks) for k in keys}


def report_lines(service, root: dict, tasks: list[dict], checkpoint: dict, partial: str | None) -> list[str]:
    app = service.app
    totals = _totals(tasks)
    children = [t for t in tasks if t["parent_id"] == root["id"]]
    lines = [
        "> [!info] Written by the SYNAPSE research queue from its own records. It lists what was done and found; "
        "it is not an expert review.",
        "",
        f"- **Request:** {truncate(root['request'], 600)}",
        f"- **Kind:** {root['kind_label']} · {QUEUE_LABELS.get(root['queue'], root['queue'])} queue · requested by "
        f"{ORIGIN_LABELS.get(root['origin'], root['origin'])} on {root['created'][:10]}",
        f"- **Status:** {root['state_label']}" + (f" (finished early: {partial})" if partial else ""),
        f"- **Work done:** {int(totals['requests'])} request(s) to free research services, "
        f"{int(totals['model_calls'])} model call(s) (local models only)" if (root["budget"] or {}).get(
            "local_only", True) else
        f"- **Work done:** {int(totals['requests'])} request(s) to free research services, "
        f"{int(totals['model_calls'])} model call(s)",
        f"- **Added:** {int(totals['sources_added'])} source(s), {int(totals['notes_created'])} note(s) in total; "
        f"{int(totals['claims_checked'])} claim check(s)",
    ]
    if root["recurrence"]:
        lines.append(f"- **Repeats:** {root['recurrence']}; the last run finished {(root['finished'] or '')[:16]} UTC")
    if children:
        lines += ["", "### Questions researched", ""]
        for child in children[:60]:
            done = "x" if child["state"] in ("completed", "flagged") else (
                "-" if child["state"] in ("failed", "cancelled") else " ")
            link = _link(app, child["note_id"]) if child["note_id"] != root["note_id"] else None
            extra = f" ({child['state_label'].lower()})" if child["state"] not in ("completed",) else ""
            lines.append(f"- [{done}] {truncate(child['title'], 200)}{extra}" + (f" · {link}" if link else ""))
    stages = checkpoint.get("stages") or {}
    monitor = stages.get("process") if root["kind"] == "monitor" else None
    search = stages.get("search") if root["kind"] == "monitor" else None
    if search and search.get("journals"):
        lines += ["", "### Journals watched", ""]
        for entry in search["journals"]:
            if entry.get("via"):
                lines.append(f"- {entry['name']}: searched in {entry.get('via_label') or entry['via']} from "
                             f"{entry['since']}; {entry['found']} record(s) found"
                             + (f" (after: {'; '.join(entry['problems'])})" if entry.get("problems") else ""))
            else:
                lines.append(f"- {entry['name']}: not searched this run ({'; '.join(entry['problems'])})")
        lines += ["", "SYNAPSE reads only the bibliographic record and, where one is published, the abstract. It "
                      "does not open articles on publishers' sites, so an article behind a paywall has not been "
                      "read in full."]
    if monitor is not None:
        new = monitor.get("new") or []
        lines += ["", f"### New publications in the last run ({len(new)})", ""]
        if not new:
            lines.append("- None found since the previous run.")
        for item in new[:30]:
            link = _link(app, item.get("note_id")) or truncate(item.get("title") or "", 160)
            venue = f" · {item['venue']}" if item.get("venue") and search and search.get("journals") else ""
            design = f" · {item['design']}" if item.get("design") else ""
            when = f" · {item.get('published') or item.get('year')}" if item.get("published") or item.get("year") \
                else ""
            read = " · record only, no abstract" if item.get("abstract") is False else ""
            lines.append(f"- {link}{venue}{design}{when}{read}" + (" · **retracted**" if item.get("retracted") else ""))
        if monitor.get("more"):
            lines += ["", f"### Found but not added ({monitor['more']})", "",
                      "More new publications were found than the research queue adds in one run. They were not "
                      "added to the vault; the next run looks at them again.", ""]
            for item in monitor.get("skipped") or []:
                title = truncate(item.get("title") or "", 160)
                lines.append(f"- {md_link(title, item.get('url'))}")
    flags: list[dict[str, Any]] = []
    for task in tasks:
        source = checkpoint if task["id"] == root["id"] else (task["checkpoint"] or {})
        flags += source.get("flags") or source.get("last_flags") or []
    if flags:
        lines += ["", f"### Findings for your review ({len(flags)})", ""]
        for flag in flags[:40]:
            kind = str(flag.get("kind") or "finding").replace("-", " ")
            lines.append(f"- {kind.capitalize()}: {truncate(flag.get('title') or '', 220)}")
        lines.append("")
        lines.append("Open the review center in SYNAPSE to accept, reject or dismiss them.")
    gaps = service.gaps.list(tasks=[t["id"] for t in tasks], status=None, limit=40)
    if gaps:
        lines += ["", "### Still unknown", ""]
        from .gaps import SHORT_LABELS

        for gap in gaps:
            lines.append(f"- {truncate(gap['topic'], 220)} ({SHORT_LABELS.get(gap['kind'], gap['kind'])})")
    return lines


def write_report(service, task_id: str, *, checkpoint: dict | None = None, partial: str | None = None) -> str | None:
    """Write or replace the "Research report" section of a top-level task's note. Returns the note id."""
    from .handlers import note_title

    app = service.app
    store = service.store
    root = store.require(task_id)
    if root["parent_id"] is not None:
        return None
    tasks = store.list(root=task_id, limit=2000)
    checkpoint = checkpoint if checkpoint is not None else (root["checkpoint"] or {})
    totals = _totals(tasks)
    did_something = any(totals[k] for k in ("requests", "model_calls", "sources_added", "notes_created",
                                            "claims_checked")) or checkpoint.get("flags") or len(tasks) > 1
    note_id = root["note_id"]
    if note_id:
        try:
            app.notes.get_row(note_id)
        except LookupError:
            note_id = None  # the note was deleted; write a new one
    if note_id is None:
        if not did_something:
            return None

        class _Ctx:  # note_title() only needs the store and the task
            pass

        ctx = _Ctx()
        ctx.store, ctx.task = store, root
        ref = app.notes.create(note_type="research", title=note_title(ctx),
                               summary=f"Research queue: {truncate(root['request'], 240)}",
                               privacy=root["privacy"], history="Created by the research queue")
        note_id = ref.id
        store.update(task_id, note_id=note_id)
        root = store.require(task_id)
    lines = report_lines(service, root, tasks, checkpoint, partial)

    def mutate(doc) -> bool:
        return doc.replace_titled_section("Research report", lines)

    app.notes.patch(note_id, mutate, actor="nocturne", history="Research report updated by the research queue")
    return note_id
