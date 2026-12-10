"""Command-line tools for curating the knowledge base: review queue, duplicates, merging and the trash."""

from __future__ import annotations

import json
import sys

from .cli_extra import _app


def _note(app, ref: str):
    """A note by id, vault path, title, alias or file name."""
    from .vault.notes import NoteNotFound

    try:
        return app.notes.get_row(ref)
    except NoteNotFound:
        row = app.notes.find_by_name(ref)
        if row is None:
            raise
        return row


def cmd_review(args) -> int:
    app = _app(args)
    if args.action == "list":
        items = app.review.list("open", kind=args.kind, limit=args.limit)
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False, default=str))
            return 0
        if not items:
            print("Nothing to review.")
        for item in items:
            choices = ", ".join(app.curation.actions_for(item["kind"]))
            print(f"{item['id']}  [{item['kind_label']}] {item['title']}\n    {item['detail'] or ''}\n    ({choices})")
        return 0
    if not args.item:
        print("Name the review item (see: synapse review list).", file=sys.stderr)
        return 2
    item = app.review.get(args.item)
    if item is None:
        print(f"No review item {args.item}.", file=sys.stderr)
        return 1
    try:
        out = app.curation.apply_review(item, args.action, note=args.note or "", actor="cli")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"{out['item']['status'].capitalize()}: {out['item']['title']}"
          + (f" ({out['item']['resolution']})" if out["item"].get("resolution") else ""))
    return 0


def cmd_duplicates(args) -> int:
    app = _app(args)
    pairs = app.curation.find_duplicates(flag=args.scan, min_score=args.min_score)
    if args.json:
        print(json.dumps(pairs, indent=2, ensure_ascii=False))
        return 0
    if not pairs:
        print("No likely duplicates found.")
    for p in pairs:
        keep = p["a"] if p["suggested_keep"] == p["a"]["id"] else p["b"]
        other = p["b"] if keep is p["a"] else p["a"]
        print(f"{p['score']:.2f}  “{p['a']['title']}” ({p['a']['path']})  ~  “{p['b']['title']}” ({p['b']['path']})")
        print(f"      {'; '.join(p['reasons'])}")
        print(f"      to merge: synapse merge {keep['id']} {other['id']}")
    if args.scan:
        print("Possible duplicates are listed in the review queue (synapse review list --kind possible-duplicate).")
    return 0


def cmd_merge(args) -> int:
    app = _app(args)
    try:
        keep, other = _note(app, args.keep), _note(app, args.other)
        plan = app.curation.merge_plan(keep["id"], other["id"])
    except (LookupError, ValueError) as exc:
        print(f"Cannot merge: {exc}", file=sys.stderr)
        return 1
    moves = plan["moves"]
    print(f"Merge “{plan['merge']['title']}” ({plan['merge']['path']})\n into “{plan['keep']['title']}” "
          f"({plan['keep']['path']})")
    print(f"  moves its text ({moves['words_of_text']} words"
          + (f"; sections {', '.join(moves['sections'])}" if moves["sections"] else "") + f"), {moves['claims']} "
          f"claim(s), {moves['relationships']} relationship(s), {moves['questions']} question(s) and "
          f"{moves['footnotes']} footnote(s)")
    print(f"  new aliases: {', '.join(plan['new_aliases']) or 'none'}; links rewritten in "
          f"{plan['rewrites']['notes']} other note(s)")
    if plan["privacy"]["changes"]:
        print(f"  privacy becomes {plan['privacy']['result']} (the stricter of the two)")
    print(f"  {plan['afterwards']}")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Add --yes to merge without a prompt.", file=sys.stderr)
            return 2
        if input("Merge? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    report = app.curation.merge(keep["id"], other["id"], actor="cli")
    print(f"Merged. {report['claims_added']} claim(s) added ({report['claims_already_there']} already there), "
          f"links updated in {report['notes_relinked']} note(s). Trash entry: {report['trash']}")
    return 0


def cmd_trash(args) -> int:
    app = _app(args, refresh=False)
    if args.action == "list":
        items = app.fs.list_trash()
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return 0
        if not items:
            print("The trash is empty.")
        for item in items:
            print(f"{item['id']}  (from {item['path']}, deleted {item['deleted']})")
        print(f"Items are kept for {app.config.vault.trash_days} days.")
        return 0
    if not args.id:
        print("Name the trash entry to restore (see: synapse trash list).", file=sys.stderr)
        return 2
    try:
        path = app.fs.restore_from_trash(args.id, actor="cli")
    except (ValueError, FileNotFoundError):
        print(f"No trash entry {args.id}.", file=sys.stderr)
        return 1
    app.indexer.index_path(path)
    app.indexer.resolve_links()
    app.sentinel.audit("cli", "trash-restored", path, args.id)
    print(f"Restored to {path}.")
    return 0


def register(sub) -> None:
    p = sub.add_parser("review", help="the review queue: list items, or accept / reject / done / dismiss one")
    p.add_argument("action", nargs="?", default="list", choices=["list", "accept", "reject", "done", "dismiss"])
    p.add_argument("item", nargs="?", help="review item id")
    p.add_argument("--note", help="why (kept with the decision)")
    p.add_argument("--kind", help="only this kind of item (list)")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("duplicates", help="find notes that may describe the same thing")
    p.add_argument("--scan", action="store_true", help="also add them to the review queue")
    p.add_argument("--min-score", type=float, default=0.7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_duplicates)

    p = sub.add_parser("merge", help="merge a duplicate note into another, keeping everything (shows the plan first)")
    p.add_argument("keep", help="the note to keep (id, path or title)")
    p.add_argument("other", help="the note to merge into it; it goes to the trash")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("trash", help="list SYNAPSE's trash or restore a file from it")
    p.add_argument("action", nargs="?", default="list", choices=["list", "restore"])
    p.add_argument("id", nargs="?", help="trash entry (for restore)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_trash)
