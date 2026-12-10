"""Command-line research queue (NOCTURNE): ``synapse task ...`` and ``synapse research ...``."""

from __future__ import annotations

import json
import sys

from .cli_extra import _app

SYMBOL = {"queued": "·", "awaiting-approval": "?", "paused": "‖", "monitoring": "↻", "waiting": "…",
          "planning": "▶", "retrieving": "▶", "processing": "▶", "analyzing": "▶", "verifying": "▶",
          "completed": "✓", "flagged": "!", "failed": "✗", "cancelled": "–"}


def _line(task: dict, indent: str = "") -> str:
    when = ""
    if task["state"] in ("queued", "monitoring") and task["scheduled_for"]:
        when = f"  (from {task['scheduled_for'][:16].replace('T', ' ')} UTC)"
    progress = f" {int(task['progress'] * 100)}%" if task["active"] and task["progress"] else ""
    return (f"{indent}{SYMBOL.get(task['state'], ' ')} {task['id']}  {task['state_label']:<20}{progress} "
            f"[{task['queue']}] {task['title'][:90]}{when}")


def cmd_task(args) -> int:
    from .nocturne.store import TaskError

    app = _app(args, refresh=args.action in ("add", "run"))
    svc = app.nocturne
    try:
        if args.action == "add":
            request = " ".join(args.text).strip()
            out = svc.submit(request, kind=args.kind, queue=args.queue, when=args.when, level=args.level,
                             recurrence=args.repeat, mode=args.mode, project=args.project,
                             journals=args.journal or None)
            task = out["task"]
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
            else:
                print(("Already queued: " if out["duplicate"] else "Queued: ") + _line(task).strip())
                if out.get("note"):
                    print(out["note"])
                if task["state"] == "awaiting-approval":
                    print(f"It needs your approval first: synapse task approve {task['id']}")
                elif not args.when or args.when == "now":
                    print("It runs while `synapse start` is running (or now with `synapse research run`).")
        elif args.action == "journals":
            from .research.journals import GROUPS, INDEX_LABELS, JOURNALS

            if args.json:
                print(json.dumps([j.as_dict() for j in JOURNALS], indent=2, ensure_ascii=False))
                return 0
            for group in GROUPS:
                print(group)
                for j in (j for j in JOURNALS if j.group == group):
                    print(f"  {j.id:<36} {j.name} ({j.field}; new records from {INDEX_LABELS[j.index]})")
            print("\nWatch journals with: synapse task add \"Monitor <topic>\" --journal nejm --journal lancet")
            print("Only bibliographic records and abstracts are read; articles are not opened on publishers' sites.")
        elif args.action == "list":
            states = args.state.split(",") if args.state else None
            tasks = svc.store.list(states=states, queue=args.queue, roots_only=not args.all, limit=args.limit)
            if args.json:
                print(json.dumps(tasks, indent=2, ensure_ascii=False, default=str))
            elif not tasks:
                print("The research queue is empty. Add a request with: synapse task add \"Learn ...\"")
            else:
                for task in tasks:
                    print(_line(task))
                    if not args.all:
                        for child in svc.store.children(task["id"]):
                            print(_line(child, "    "))
        elif args.action == "show":
            task = svc.detail(_one(args))
            if args.json:
                print(json.dumps(task, indent=2, ensure_ascii=False, default=str))
            else:
                print(_line(task).strip())
                print(f"Request: {task['request']}")
                print(f"Kind: {task['kind_label']}  ·  origin: {task['origin']}  ·  level: {task['level'] or '-'}"
                      f"  ·  attempts: {task['attempts']}/{task['max_attempts']}")
                if task["message"]:
                    print(f"Now: {task['message']}")
                if task.get("note"):
                    print(f"Note: {task['note']['path']}")
                usage = task["usage"] or {}
                if usage:
                    print("Used: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in usage.items() if v))
                if task["children"]:
                    print("Sub-tasks:")
                    for child in task["children"]:
                        print(_line(child, "  "))
                print("History:")
                for ev in task["events"][-25:]:
                    print(f"  {ev['ts'][:19].replace('T', ' ')}  {ev['kind']:<8} {ev['message'] or ev['state'] or ''}")
        elif args.action in ("pause", "resume", "cancel", "approve", "retry", "run-now"):
            for task_id in args.ids:
                task = svc.action(task_id, args.action)
                print(_line(task).strip())
        elif args.action == "status":
            status = svc.status()
            if args.json:
                print(json.dumps(status, indent=2, ensure_ascii=False, default=str))
            else:
                _print_status(status)
        return 0
    except LookupError as exc:
        print(f"No such task: {exc}", file=sys.stderr)
        return 1
    except TaskError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        app.shutdown()


def _one(args) -> str:
    from .nocturne.store import TaskError

    if len(args.ids) != 1:
        raise TaskError("Give exactly one task id.")
    return args.ids[0]


def _print_status(status: dict) -> None:
    print(f"Research queue: {'on' if status['enabled'] else 'off'} · scheduler {status['scheduler']} · autonomy "
          f"{status['autonomy']} · schedule {status['schedule']}")
    for queue, info in status["queues"].items():
        gate = info["gate"]
        reasons = "; ".join(r["detail"] for r in gate["reasons"] if not r["ok"])
        print(f"  {info['label']:<20} {'may run now' if gate['ok'] else 'waiting: ' + reasons}")
    counts = status["counts"]
    print(f"Tasks: {counts['running']} running, {counts['waiting']} waiting, {counts['needs_approval']} need approval")
    today = status["today"]
    limits = status["limits"]
    print(f"Today: {today['requests']}/{limits['max_requests_per_day']} outside requests, "
          f"{today['notes_created']} new notes, {today['tasks_finished']} tasks finished")
    sensors = status["sensors"]
    print(f"This computer: CPU {sensors.get('cpu_percent')}% · memory {sensors.get('memory_percent')}% · "
          f"{'on battery' if sensors.get('on_battery') else 'mains power or unknown'}")


def cmd_research(args) -> int:
    app = _app(args)
    try:
        if args.action == "run":
            queues = tuple(args.queue) if args.queue else ("interactive", "background", "deep")
            ran = app.nocturne.run_pending(queues=queues, max_tasks=args.max, respect_gates=not args.ignore_limits)
            if not ran:
                status = app.nocturne.status()
                print("Nothing ran.")
                for info in status["queues"].values():
                    if not info["gate"]["ok"]:
                        print(f"  {info['label']}: " + "; ".join(r["detail"] for r in info["gate"]["reasons"]
                                                                if not r["ok"]))
            for item in ran:
                task = app.nocturne.store.require(item["task"])
                print(_line(task))
        elif args.action == "gaps":
            gaps = app.nocturne.gaps.list(status=args.status or None, limit=args.limit)
            if args.json:
                print(json.dumps(gaps, indent=2, ensure_ascii=False, default=str))
            for gap in gaps:
                print(f"{gap['id']}  {gap['kind']:<15} {gap['status']:<12} {gap['relevance']:.2f}  {gap['topic'][:100]}")
        return 0
    finally:
        app.shutdown()


def _bar(part: int, whole: int, width: int = 20) -> str:
    filled = round(width * part / whole) if whole else 0
    return "█" * filled + "·" * (width - filled)


def cmd_genesis(args) -> int:
    from .genesis import LEVEL_LABELS, plan_units
    from .nocturne.store import TaskError

    app = _app(args, refresh=args.action in ("coverage", "show", "plan"))
    try:
        gen = app.genesis
        cat = gen.catalog
        if args.action == "check":
            problems = cat.problems()
            for p in problems:
                print("problem:", p)
            print(f"{len(cat.disciplines)} curricula, {len(cat.units)} units, {len(cat.links)} cross-links: "
                  + ("no problems." if not problems else f"{len(problems)} problem(s)."))
            return 1 if problems else 0
        if args.action == "coverage":
            summary = gen.coverage().summary()
            if args.json:
                print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
                return 0
            print("Curriculum coverage (counts notes in your vault; it does not measure understanding)\n")
            print(f"{'curriculum':<40} {'acquired':>17} {'synthesized':>11} {'verified':>8} {'connected':>9}")
            for d in summary["disciplines"]:
                t = d["totals"]
                print(f"{d['title'][:40]:<40} {_bar(t['acquired'], t['concepts'], 8)} {t['acquired']:>3}/{t['concepts']:<4}"
                      f" {t['synthesized']:>11} {t['verified']:>8} {t['connected']:>9}")
            t, lk = summary["totals"], summary["links"]
            print(f"\nAll curricula: {t['acquired']} of {t['concepts']} concepts acquired, {t['synthesized']} "
                  f"synthesized, {t['verified']} with verified claims, {t['connected']} connected, {t['review']} "
                  f"awaiting review. Cross-links: {lk['linked']} of {lk['total']} present in the vault.")
            return 0
        if args.action == "show":
            did = (args.target or [None])[0]
            if did not in cat.disciplines:
                print("Curricula: " + ", ".join(cat.disciplines), file=sys.stderr)
                return 2
            d = gen.coverage().discipline(did)
            if args.json:
                print(json.dumps(d, indent=2, ensure_ascii=False, default=str))
                return 0
            print(f"{d['title']}: {d['summary']}\n")
            for u in d["unit_list"]:
                t = u["totals"]
                mark = "✓" if u["covered"] else " "
                print(f"{mark} [{LEVEL_LABELS[u['level']]}] {u['title']} ({u['id']}): {t['acquired']}/{t['concepts']} "
                      f"acquired, {t['synthesized']} synthesized")
                if args.verbose:
                    for c in u["concepts"]:
                        flags = "".join(ch if c[s] else "·" for ch, s in (("A", "acquired"), ("I", "indexed"),
                                        ("S", "synthesized"), ("V", "verified"), ("C", "connected"), ("R", "review")))
                        print(f"      {flags} {c['name']}")
            if d["references"]:
                print("\nSuggested open resources (titles as published; not checked by SYNAPSE):")
                for r in d["references"]:
                    print(f"  - {r['title']}, {r.get('publisher', '')}")
            return 0
        if args.action == "plan":
            topic = " ".join(args.target)
            planned = plan_units(app, topic, args.level)
            if planned is None:
                print(f"No curriculum covers {topic!r}.")
                return 1
            label, units, skipped = planned
            print(f"{label}: {len(units)} unit(s) to study" + (f", {len(skipped)} already covered" if skipped else ""))
            for u in units:
                print(f"  [{LEVEL_LABELS[u.level]}] {u.title} ({u.id})")
            return 0
        if args.action == "learn":
            target = (args.target or [None])[0]
            unit = target if target in cat.units else None
            out = gen.learn(discipline=None if unit else target, unit=unit, level=args.level, when=args.when)
            print(("Already queued: " if out["duplicate"] else "Queued: ") + _line(out["task"]).strip())
            return 0
        return 2
    except (LookupError, ValueError, TaskError) as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 1
    finally:
        app.shutdown()


def register(sub) -> None:
    p = sub.add_parser("genesis", help="curricula: coverage of each discipline, study plans, learning tasks")
    p.add_argument("action", choices=["coverage", "show", "plan", "learn", "check"])
    p.add_argument("target", nargs="*", help="a curriculum id (show, learn), a unit id (learn) or a topic (plan)")
    p.add_argument("--level", choices=["introductory", "undergraduate", "advanced-undergraduate", "graduate",
                                       "research"])
    p.add_argument("--when", default="tonight", help="when a learning task runs: now, tonight (default) or a time")
    p.add_argument("--verbose", "-v", action="store_true", help="show every concept's status")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_genesis)

    p = sub.add_parser("task", help="the research queue: add, list, show, pause, resume, cancel, approve tasks")
    p.add_argument("action", choices=["add", "list", "show", "pause", "resume", "cancel", "approve", "retry",
                                      "run-now", "status", "journals"])
    p.add_argument("ids", nargs="*", help="task id(s), or the request text for 'add'")
    p.add_argument("--kind", choices=["question", "investigate", "learn", "monitor", "gaps", "contradictions",
                                      "verify"], help="kind of task (guessed from the text if left out)")
    p.add_argument("--queue", choices=["interactive", "background", "deep"])
    p.add_argument("--when", help="now (default), tonight, or an ISO date and time")
    p.add_argument("--level", choices=["introductory", "undergraduate", "advanced-undergraduate", "graduate",
                                       "research"])
    p.add_argument("--repeat", help="daily, weekly, monthly or 'every N days' (monitoring repeats weekly)")
    p.add_argument("--mode", help="research mode (standard, deep, literature-review, ...)")
    p.add_argument("--project")
    p.add_argument("--journal", action="append", metavar="JOURNAL",
                   help="watch only this journal (repeatable; 'synapse task journals' lists them)")
    p.add_argument("--state", help="comma-separated states to list")
    p.add_argument("--all", action="store_true", help="list sub-tasks as separate rows")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")

    def task_entry(args):
        if args.action == "add":
            args.text = args.ids
        return cmd_task(args)

    p.set_defaults(func=task_entry)

    p = sub.add_parser("research", help="run due research tasks now, or list knowledge gaps")
    p.add_argument("action", choices=["run", "gaps"])
    p.add_argument("--queue", action="append", choices=["interactive", "background", "deep"])
    p.add_argument("--max", type=int, default=20, help="run at most this many tasks")
    p.add_argument("--ignore-limits", action="store_true",
                   help="run even outside the schedule or while the computer is busy (budgets still apply)")
    p.add_argument("--status", default="open")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_research)
