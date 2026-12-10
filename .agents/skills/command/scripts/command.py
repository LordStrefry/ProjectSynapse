#!/usr/bin/env python3
"""Local project memory and delegation allowance checks."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

PACKAGE = Path(__file__).resolve().parents[1]
KINDS = ("task", "architecture", "decision", "research", "issue", "security",
         "testing", "retrospective", "session", "report")
MODES = ("eco", "standard", "command")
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
        files = {
            "config.json": template("config.json"),
            "index.md": f"# {title}\n\n- [Project overview](overview.md)\n"
                        "- [Approved preferences](user-preferences.md)\n"
                        "- [Improvement backlog](improvements.md)\n\n## Notes\n",
            "overview.md": template("overview.md"),
            "user-preferences.md": "# Approved preferences\n",
            "improvements.md": "# Improvement backlog\n",
        }
        for name, content in files.items():
            path = safe_path(memory / name)
            if not path.exists():
                atomic_write(path, content)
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


def new_note(memory, kind, slug, title):
    title = validate_title(title)
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or len(slug) > 80:
        raise ValueError("Use a lowercase slug with letters, digits and single hyphens (up to 80 characters).")
    relative = f"notes/{kind}/{slug}.md"
    note = safe_path(memory / relative)
    index_path = memory / "index.md"
    with writer(memory):
        index = read(index_path)
        if note.exists() or relative in INDEX_LINK.findall(index):
            raise ValueError(f"Note already exists or is indexed: {relative}")
        body = (template(TEMPLATES[kind] + ".md") if kind in TEMPLATES
                else "## Findings\n\n## Evidence and open questions\n")
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        content = (f'---\nid: "{kind}/{slug}"\nkind: "{kind}"\nstatus: "active"\n'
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
    if issues:
        raise ValueError("\n".join(issues))
    print(f"Memory check passed ({len(notes)} indexed notes).")


def allowance(memory, mode, active, started, slots):
    limits = configuration(memory)[mode]
    if not 0 <= active <= started or slots < 0:
        raise ValueError("Counts must be nonnegative, and active cannot exceed started.")
    remaining = max(0, min(limits["concurrent"] - active, limits["total"] - started, slots))
    print(json.dumps({"mode": mode, "available_starts": remaining,
                      "concurrent_limit": limits["concurrent"], "total_limit": limits["total"]}))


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
    budget = actions.add_parser("allowance")
    budget.add_argument("mode", choices=MODES)
    for option in ("active", "started", "slots"):
        budget.add_argument("--" + option, type=int, required=True)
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
        else:
            allowance(memory, args.mode, args.active, args.started, args.slots)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
