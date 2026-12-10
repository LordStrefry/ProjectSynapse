#!/usr/bin/env python3
"""Local project memory, routing, and decision follow-up."""
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

PACKAGE = Path(__file__).resolve().parents[1]
KINDS = ("task", "architecture", "decision", "research", "issue", "security",
         "testing", "retrospective", "session", "report")
MODES = ("eco", "standard", "command")
FACTORS = ("dependencies", "multiple-domains", "uncertainty", "parallel-work", "verification")
IMPACTS = ("routine", "major", "consequential")
DECISION_FIELDS = ("status", "scope", "approval", "owner", "review_on")
DECISION_STATES = ("proposed", "deferred", "approved", "rejected", "superseded")
TEMPLATES = {"task": "project-task", "decision": "decision",
             "session": "session", "retrospective": "retrospective"}
INDEX_LINK = re.compile(r"^\s*-\s+\[[^\]]+\]\((notes/[a-z0-9/-]+\.md)\)", re.M)
CREATED = re.compile(r'^created: "[^"\n]+"$', re.M)


def safe_path(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"Memory paths cannot redirect outside their location: {path}")
    return path


def read(path):
    return safe_path(path).read_text(encoding="utf-8")


def atomic_write(path, content):
    safe_path(path)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            delete=False, newline="\n") as output:
        temporary = Path(output.name)
        try:
            output.write(content)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def writer(memory):
    lock = safe_path(memory / ".write-lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError(f"Memory is locked at {lock}. Verify no writer is active before clearing the lock.")
    try:
        yield
    finally:
        lock.rmdir()


def template(name):
    return read(PACKAGE / "templates" / name)


def validate_title(title):
    if not title.strip() or any(ord(char) < 32 or char in "[]<>\\" for char in title):
        raise ValueError("Use a single-line title without brackets, angle brackets or backslashes.")
    return title.strip()


def initialize(memory, title):
    title = validate_title(title)
    memory.mkdir(exist_ok=True)
    with writer(memory):
        context_link = "- [Executive context](executive-context.md)"
        files = {
            "config.json": template("config.json"),
            "index.md": f"# {title}\n\n- [Project overview](overview.md)\n"
                        f"{context_link}\n"
                        "- [Approved preferences](user-preferences.md)\n"
                        "- [Improvement backlog](improvements.md)\n\n## Notes\n",
            "overview.md": template("overview.md"),
            "executive-context.md": template("executive-context.md"),
            "user-preferences.md": "# Approved preferences\n",
            "improvements.md": "# Improvement backlog\n",
        }
        for name, content in files.items():
            path = safe_path(memory / name)
            if not path.exists():
                atomic_write(path, content)
        index_path = memory / "index.md"
        index = read(index_path)
        if not re.search(r"\]\(executive-context\.md\)", index):
            before, marker, after = index.partition("\n## Notes\n")
            atomic_write(index_path, f"{before.rstrip()}\n\n{context_link}\n{marker}{after}")
    print(memory)


def configuration(memory):
    data = json.loads(read(memory / "config.json"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Unsupported configuration version.")
    modes = data.get("modes")
    if not isinstance(modes, dict) or set(modes) != set(MODES):
        raise ValueError("Configuration must define eco, standard and command modes.")
    for mode, limits in modes.items():
        if not isinstance(limits, dict) or set(limits) != {"concurrent", "total"}:
            raise ValueError(f"Invalid limits for {mode}.")
        concurrent, total = limits["concurrent"], limits["total"]
        if (type(concurrent) is not int or type(total) is not int
                or not 0 <= concurrent <= total or (concurrent == 0 and total != 0)):
            raise ValueError(f"Invalid limits for {mode}.")
        if (mode == "eco" and total != 0) or (mode == "standard" and concurrent > 3):
            raise ValueError(f"{mode} limits exceed the mode ceiling.")
    return modes


def note_path(memory, kind, slug):
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or len(slug) > 80:
        raise ValueError("Use a lowercase slug with letters, digits and single hyphens (up to 80 characters).")
    return safe_path(memory / "notes" / kind / (slug + ".md"))


def new_note(memory, kind, slug, title):
    title = validate_title(title)
    note = note_path(memory, kind, slug)
    relative = note.relative_to(memory).as_posix()
    index_path = memory / "index.md"
    with writer(memory):
        index = read(index_path)
        if note.exists() or relative in INDEX_LINK.findall(index):
            raise ValueError(f"Note already exists or is indexed: {relative}")
        body = (template(TEMPLATES[kind] + ".md") if kind in TEMPLATES
                else "## Findings\n\n## Evidence and open questions\n")
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        status = "proposed" if kind == "decision" else "active"
        content = (f'---\nid: "{kind}/{slug}"\nkind: "{kind}"\nstatus: "{status}"\n'
                   f'created: "{created}"\n---\n\n# {title}\n\n{body}')
        note.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(note, content)
        try:
            atomic_write(index_path, f"{index.rstrip()}\n- [{title}]({relative})\n")
        except OSError:
            note.unlink()
            raise
    print(note)


def check(memory):
    configuration(memory)
    for filename in ("overview.md", "user-preferences.md", "improvements.md"):
        read(memory / filename)
    links = INDEX_LINK.findall(read(memory / "index.md"))
    notes = {}
    for folder in KINDS:
        source = safe_path(memory / "notes" / folder)
        for path in sorted(source.glob("*.md")):
            relative = path.relative_to(memory).as_posix()
            notes[relative] = read(path)
    issues = []
    if len(links) != len(set(links)):
        issues.append("Duplicate note index link.")
    issues.extend(f"Missing note: {name}" for name in sorted(set(links) - notes.keys()))
    issues.extend(f"Unindexed note: {name}" for name in sorted(notes.keys() - set(links)))
    for name, body in notes.items():
        parts = body.split("\n---\n", 1)
        if (not body.startswith("---\n") or len(parts) != 2
                or not CREATED.search(parts[0])
                or not re.search(r'^status: "[^"\n]+"$', parts[0], re.M)
                or f'id: "{name[6:-3]}"' not in parts[0].splitlines()
                or f'kind: "{name.split("/")[1]}"' not in parts[0].splitlines()):
            issues.append(f"Invalid frontmatter: {name}")
        elif name.startswith("notes/decision/"):
            parse_decision(memory / name, body)
    if issues:
        raise ValueError("\n".join(issues))
    print(f"Memory check passed ({len(notes)} indexed notes).")


def route(memory, requested_mode, impact, factors):
    limits = configuration(memory)
    score = len(set(factors))
    if requested_mode != "auto":
        mode = requested_mode
    elif impact != "routine" or score >= 3:
        mode = "command"
    elif score:
        mode = "standard"
    else:
        mode = "eco"
    print(json.dumps({"mode": mode, "factors": sorted(set(factors)),
                      "boardroom": impact != "routine",
                      "approval_required": impact == "consequential", **limits[mode]}))


def allowance(memory, mode, active, started, slots, depth=0):
    limits = configuration(memory)[mode]
    if not 0 <= active <= started or slots < 0 or depth < 0:
        raise ValueError("Counts and depth must be nonnegative, and active cannot exceed started.")
    remaining = max(0, min(limits["concurrent"] - active, limits["total"] - started, slots))
    if depth:
        remaining = 0
    print(json.dumps({"mode": mode, "available_starts": remaining,
                      "concurrent_limit": limits["concurrent"], "total_limit": limits["total"]}))


def calendar_day(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use YYYY-MM-DD for review dates.")
    return date.fromisoformat(value)


def read_decision(path):
    return parse_decision(path, read(path))


def parse_decision(path, document):
    front, marker, body = document.removeprefix("---\n").partition("\n---\n")
    if not document.startswith("---\n") or not marker:
        raise ValueError(f"Expected decision frontmatter in {path.name}.")
    values = {}
    retained = []
    for line in front.splitlines():
        key, _, raw = line.partition(": ")
        if key not in DECISION_FIELDS:
            retained.append(line)
            continue
        value = json.loads(raw)
        if key in values or not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid {key} in {path.name}.")
        values[key] = value
    if values.get("status") == "active":  # Decision notes from 0.1.
        values["status"] = "proposed"
    if values.get("status") not in DECISION_STATES:
        raise ValueError(f"Invalid decision status in {path.name}.")
    if f'id: "decision/{path.stem}"' not in retained or 'kind: "decision"' not in retained:
        raise ValueError(f"Invalid decision id or kind in {path.name}.")
    if values["status"] == "approved" and not {"scope", "approval", "owner"} <= values.keys():
        raise ValueError(f"Approved decision is missing its approval record in {path.name}.")
    if "review_on" in values:
        calendar_day(values["review_on"])
    return values, retained, body


def record_text(value, name):
    if not value or not value.strip() or len(value.splitlines()) != 1 or any(ord(c) < 32 for c in value):
        raise ValueError(f"Provide a single-line {name}.")
    return value.strip()


def record_decision(memory, args):
    path = note_path(memory, "decision", args.slug)
    with writer(memory):
        values, front, body = read_decision(path)
        action = args.outcome
        previous = values["status"]
        evidence = record_text(args.evidence, "evidence reference or review result")
        if action == "review":
            if previous != "approved":
                raise ValueError("Only approved decisions can be reviewed. Resolve deferred decisions first.")
        elif previous not in ("proposed", "deferred"):
            raise ValueError("This decision was already resolved. Create a new decision for changed scope.")

        if action != "approve" and args.scope is not None:
            raise ValueError("Only approval records an implementation scope.")
        if action == "reject" and (args.owner is not None or args.review_on is not None):
            raise ValueError("Rejected decisions do not schedule a follow-up.")
        if action in ("approve", "defer") and (not args.owner or not args.review_on):
            raise ValueError("Approval and deferral require a follow-up owner and review date.")
        if args.owner is not None:
            values["owner"] = record_text(args.owner, "follow-up owner")
        if args.review_on is not None:
            values["review_on"] = calendar_day(args.review_on).isoformat()
        else:
            values.pop("review_on", None)

        if action == "approve":
            values.update(status="approved", approval=evidence,
                          scope=record_text(args.scope, "human-approved scope"))
        elif action == "defer":
            values["status"] = "deferred"
        elif action == "reject":
            values["status"] = "rejected"
            values.pop("owner", None)

        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = [f"### {stamp} · {action}", "", f"- Evidence or outcome: {evidence}"]
        for field, label in (("scope", "Approved scope"), ("owner", "Follow-up owner"),
                             ("review_on", "Review date")):
            if field in values:
                entry.append(f"- {label}: {values[field]}")
        metadata = "\n".join([*front, *(f"{key}: {json.dumps(value, ensure_ascii=False)}"
                                           for key, value in values.items())])
        entry_text = "\n".join(entry)
        history = "" if "\n## Decision history\n" in body else "\n\n## Decision history"
        atomic_write(path, f"---\n{metadata}\n---\n{body.rstrip()}{history}\n\n{entry_text}\n")
    print(path)


def decision_gate(memory, slug, scope):
    path = note_path(memory, "decision", slug)
    values, _, _ = read_decision(path)
    if values["status"] != "approved" or values["scope"] != record_text(scope, "requested scope"):
        raise ValueError("No recorded human approval for this exact scope.")
    print(json.dumps({"decision": slug, "scope": values["scope"], "approval": values["approval"]}))


def decisions(memory, state, on):
    as_of = calendar_day(on) if on else date.today()
    index = read(memory / "index.md")
    results = []
    for relative in dict.fromkeys(INDEX_LINK.findall(index)):
        if not relative.startswith("notes/decision/"):
            continue
        path = note_path(memory, "decision", Path(relative).stem)
        if path.relative_to(memory).as_posix() != relative:
            raise ValueError(f"Invalid decision link: {relative}")
        values, _, _ = read_decision(path)
        due = (values["status"] in ("approved", "deferred") and "review_on" in values
               and calendar_day(values["review_on"]) <= as_of)
        if state == "all" or state == values["status"] or (state == "due" and due):
            results.append({"id": path.stem, "path": relative, **values, "due": due})
    print(json.dumps(results, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Explicit project root")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("init").add_argument("title")
    note = actions.add_parser("new")
    note.add_argument("kind", choices=KINDS)
    note.add_argument("slug")
    note.add_argument("title")
    actions.add_parser("status")
    actions.add_parser("check")
    routing = actions.add_parser("route", help="Select a mode and identify decision gates")
    routing.add_argument("--mode", choices=("auto", *MODES), default="auto")
    routing.add_argument("--impact", choices=IMPACTS, default="routine")
    routing.add_argument("--factor", choices=FACTORS, action="append", default=[])
    budget = actions.add_parser("allowance")
    budget.add_argument("mode", choices=MODES)
    for option in ("active", "started", "slots"):
        budget.add_argument("--" + option, type=int, required=True)
    budget.add_argument("--depth", type=int, default=0, help="Chair is 0; workers cannot delegate")
    decision = actions.add_parser("decision", help="Record a decision outcome or review")
    decision.add_argument("slug")
    decision.add_argument("outcome", choices=("approve", "defer", "reject", "review"))
    decision.add_argument("--evidence", required=True,
                          help="Direct human approval reference for approval, or outcome summary")
    decision.add_argument("--scope", help="Exact scope the human approved")
    decision.add_argument("--owner", help="Follow-up owner")
    decision.add_argument("--review-on", help="Follow-up date, YYYY-MM-DD")
    gate = actions.add_parser("gate", help="Check for a recorded approval of this exact scope")
    gate.add_argument("slug")
    gate.add_argument("--scope", required=True)
    listing = actions.add_parser("decisions", help="List indexed decisions or due follow-ups")
    listing.add_argument("--state", choices=("all", "due", *DECISION_STATES), default="approved")
    listing.add_argument("--on", help="Evaluate follow-ups on YYYY-MM-DD (default: today)")
    args = parser.parse_args()
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Project root must be a directory.")
        memory = safe_path(root / ".command")
        if args.action == "init":
            initialize(memory, args.title)
        elif args.action == "new":
            new_note(memory, args.kind, args.slug, args.title)
        elif args.action == "check":
            check(memory)
        elif args.action == "status":
            print(read(memory / "index.md"), end="")
        elif args.action == "route":
            route(memory, args.mode, args.impact, args.factor)
        elif args.action == "allowance":
            allowance(memory, args.mode, args.active, args.started, args.slots, args.depth)
        elif args.action == "decision":
            record_decision(memory, args)
        elif args.action == "gate":
            decision_gate(memory, args.slug, args.scope)
        elif args.action == "decisions":
            decisions(memory, args.state, args.on)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
