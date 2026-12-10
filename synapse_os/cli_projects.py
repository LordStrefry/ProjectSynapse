"""Command-line project workspaces (STRATEGIST): ``synapse project ...``."""

from __future__ import annotations

import json
import sys

from .cli_extra import _app

MARK = {True: "☑", False: "☐"}


def _print_dashboard(d: dict) -> None:
    head = f"{d['title']}  ·  {d['status']}"
    if d["target"]:
        head += f"  ·  target {d['target']}" + (f" ({d['days_left']} days)" if d["days_left"] is not None else "")
    if d["sharing"] == "isolated":
        head += "  ·  isolated"
    print(head)
    print(f"{d['path']}")
    if d["overview"]:
        print(f"\n{d['overview']}")
    p = d["progress"]
    if p["percent"] is not None:
        print(f"\nProgress: {p['percent']}% of {p['basis']}")
    if d["objectives"]:
        print("\nObjectives")
        for o in d["objectives"]:
            print(f"  {MARK[bool(o.get('done'))]} {o['text']}")
    if d["milestones"]:
        print("\nMilestones")
        for m in d["milestones"]:
            when = f"  📅 {m['due']}" if m["due"] else ""
            late = "  OVERDUE" if m["overdue"] else ""
            print(f"  {MARK[m['done']]} {m['text']}{when}{late}   [{m['id']}]")
    if d["tasks"]:
        print(f"\nTasks ({p['tasks']['open']} open, {p['tasks']['overdue']} overdue, {p['tasks']['blocked']} blocked)")
        for t in d["tasks"]:
            when = f"  📅 {t['due']}" if t["due"] else ""
            flags = ("  OVERDUE" if t["overdue"] else "") + ("  blocked" if t["blocked"] else "")
            where = "" if t["note_id"] == d["id"] else f"  (in {t['note_title']})"
            print(f"  {MARK[t['done']]} {t['text']}{when}{flags}{where}   [{t['id']}]")
    if d["decisions"]:
        print("\nDecisions")
        for x in d["decisions"]:
            print(f"  {x['date'] or '          '}  {x.get('title') or x['text']}"
                  + (f" — {x['rationale']}" if x.get("rationale") else ""))
    open_q = [q for q in d["questions"] if not q["answered"]]
    if open_q:
        print("\nOpen questions")
        for q in open_q:
            print(f"  ? {q['text']}" + ("" if q["note_id"] == d["id"] else f"  (in {q['note_title']})"))
    deps = d["dependencies"]
    if deps["requires"]:
        print("\nNeeds first")
        for x in deps["requires"]:
            state = x.get("project_status") or (f"mastery: {x['mastery']}" if x.get("mastery") else "")
            print(f"  → {x['title']}" + (f"  ({state})" if state else ""))
    if d["knowledge"]:
        print(f"\nKnowledge ({len(d['knowledge'])})")
        for k in d["knowledge"][:15]:
            print(f"  • {k['title']}  [{', '.join(k['via'])}]")
    if d["documents"]:
        print(f"\nDocuments ({len(d['documents'])})")
        for k in d["documents"][:10]:
            print(f"  • {k['title']}")
    if d["shared_with"]:
        print("\nShares knowledge with")
        for s in d["shared_with"]:
            print(f"  ↔ {s['title']} ({s['shared']} note(s): {', '.join(s['examples'])})")
    if d["conversations"]:
        print(f"\nConversations ({len(d['conversations'])})")
        for c in d["conversations"][:8]:
            print(f"  ✎ {(c.get('updated') or c.get('created') or '')[:10]}  {c['title']}")
    if d["progress_log"]:
        print("\nProgress log (latest)")
        for e in d["progress_log"][-6:]:
            print(f"  {e['date'] or '          '}  {e['text']}")


def _find_task(app, project: str, text: str) -> str:
    d = app.projects.dashboard(project)
    needle = text.casefold()
    matches = [t for t in d["milestones"] + d["tasks"] if needle in t["text"].casefold()]
    if not matches:
        raise LookupError(f"No task or milestone in “{d['title']}” contains “{text}”.")
    if len(matches) > 1:
        names = "; ".join(t["text"] for t in matches[:5])
        raise LookupError(f"Several tasks match “{text}”: {names}. Use the task id shown by: synapse project show")
    return matches[0]["id"]


def cmd_project(args) -> int:
    app = _app(args)
    p = app.projects
    a = args.action
    try:
        if a == "list":
            items = p.list(include_closed=not args.open)
            if args.json:
                print(json.dumps(items, indent=2, ensure_ascii=False))
                return 0
            if not items:
                print("No projects yet. Start one with: synapse project new \"Name\"")
            for x in items:
                pct = f"{x['percent']:>3}%" if x["percent"] is not None else "   –"
                late = x["tasks"]["overdue"] + x["milestones"]["overdue"]
                print(f"{pct}  {x['title']}  ·  {x['status']}"
                      + (f"  ·  {late} overdue" if late else "")
                      + f"  ·  {x['notes']} note(s), {x['conversations']} conversation(s)")
            return 0
        if a == "agenda":
            out = p.agenda(days=args.days)
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
                return 0
            if not out["items"]:
                print(f"Nothing due before {out['until']}.")
            for t in out["items"]:
                when = t["due"] or "no date"
                flag = "  OVERDUE" if t["overdue"] else ("  blocked" if t["blocked"] else "")
                print(f"{when:>10}  {t['text']}  ({t['project_title']}){flag}")
            return 0
        if a == "new":
            d = p.create(args.name, overview=args.overview or "", objectives=args.objective or [], target=args.target,
                         sharing="isolated" if args.isolated else "open", actor="cli")
            print(f"Created {d['path']}")
            return 0
        if not args.name:
            print("Name the project.", file=sys.stderr)
            return 2
        if a == "show":
            d = p.dashboard(args.name)
            if args.json:
                print(json.dumps(d, indent=2, ensure_ascii=False))
            else:
                _print_dashboard(d)
            return 0
        if a == "related":
            items = p.related_knowledge(args.name)
            if args.json:
                print(json.dumps(items, indent=2, ensure_ascii=False))
                return 0
            for x in items:
                print(f"{x['title']}  ({x['type']})\n    {'; '.join(x['reasons'])}")
            if items:
                print("\nAdd one with: synapse project attach \"<project>\" \"<note>\"")
            return 0
        if a == "done":
            task_id = args.name if "#T" in args.name and not args.text else _find_task(app, args.name, args.text or "")
            out = p.set_task_done(task_id, not args.undo, actor="cli")
            print(("Done: " if not args.undo else "Reopened: ") + out["text"] + ("" if out["changed"] else " (no change)"))
            return 0
        if not args.text and a not in ("status", "share"):
            print("Give the text (in quotes).", file=sys.stderr)
            return 2
        if a == "task":
            p.add_task(args.name, args.text, due=args.due, priority=args.priority, actor="cli")
        elif a == "milestone":
            p.add_milestone(args.name, args.text, due=args.due, actor="cli")
        elif a == "objective":
            p.add_objective(args.name, args.text, actor="cli")
        elif a == "decide":
            p.add_decision(args.name, args.text, rationale=args.why or "", actor="cli")
        elif a == "log":
            p.log_progress(args.name, args.text, actor="cli")
        elif a == "question":
            p.add_question(args.name, args.text, actor="cli")
        elif a == "attach":
            out = p.attach(args.name, args.text, actor="cli")
            print("Attached." if out["changed"] else "Already part of the project.")
            return 0
        elif a == "detach":
            out = p.detach(args.name, args.text, actor="cli")
            print("Detached." if out["changed"] else "It was not part of the project.")
            return 0
        elif a == "needs":
            p.add_dependency(args.name, args.text, actor="cli")
        elif a == "status":
            if not args.text:
                print("Give the new status: planning, active, paused, completed or archived.", file=sys.stderr)
                return 2
            out = p.set_status(args.name, args.text, note=args.why or "", actor="cli")
            print(f"Status: {out.get('previous', out['status'])} → {out['status']}" if out["changed"] else "No change.")
            return 0
        elif a == "share":
            if args.text not in ("open", "isolated"):
                print("Sharing is “open” or “isolated”.", file=sys.stderr)
                return 2
            p.update(args.name, sharing=args.text, actor="cli")
        print("Saved.")
        return 0
    except LookupError as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1


def register(sub) -> None:
    p = sub.add_parser("project", help="project workspaces: tasks, milestones, decisions, progress, shared knowledge")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "agenda", "new", "show", "task", "milestone", "objective", "done", "decide", "log",
                            "question", "attach", "detach", "needs", "status", "share", "related"])
    p.add_argument("name", nargs="?", help="the project (title, alias, id or path); a task id for done")
    p.add_argument("text", nargs="?", help="task / milestone / decision / log text, a note to attach, or a status")
    p.add_argument("--due", help="due date YYYY-MM-DD")
    p.add_argument("--priority", choices=["highest", "high", "medium", "low", "lowest"])
    p.add_argument("--why", help="rationale for a decision, or a note on a status change")
    p.add_argument("--objective", action="append", help="an objective of a new project (repeatable)")
    p.add_argument("--overview", help="overview of a new project")
    p.add_argument("--target", help="target date of a new project")
    p.add_argument("--isolated", action="store_true", help="keep a new project's notes out of other contexts")
    p.add_argument("--undo", action="store_true", help="with done: reopen the task")
    p.add_argument("--open", action="store_true", help="with list: hide completed and archived projects")
    p.add_argument("--days", type=int, default=14, help="with agenda: how far ahead")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_project)
