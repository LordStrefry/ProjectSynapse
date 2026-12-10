"""Project workspaces (STRATEGIST).

A project is one Markdown note of ``type: project``; everything about it stays readable in Obsidian:

    ## Overview            free text
    ## Objectives          - [ ] objective                      (checkboxes optional)
    ## Milestones          - [ ] milestone 📅 2027-01-15         (Obsidian Tasks dates; ✅ date once reached)
    ## Tasks               - [ ] task 📅 2027-01-10 🆔 a1 ⛔ b2    (🆔/⛔ are Obsidian Tasks dependencies)
    ## Decisions           - 2026-12-10 · **Decision** — rationale ^d-xxxx
    ## Open Questions      - [ ] question ^q-xxxx                (SYNAPSE's managed questions section)
    ## Progress Log        - 2026-12-10 · what happened
    ## Relationships       - requires:: [[Biostatistics]]        (dependencies on knowledge or on other projects)

Knowledge is shared between projects without copies: a note joins a project through its own frontmatter
(``projects: ["[[Dengue Review]]"]``), so one concept note can serve any number of projects. A project marked
``sharing: isolated`` keeps the notes that belong only to it out of every other context SYNAPSE assembles for the
AI (other projects' questions and questions asked outside any project); the notes stay visible to you in search.
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from ..util import loads, normalize_name, truncate, utcnow
from ..vault.markdown import (
    DONE_DATE_RE,
    NoteDocument,
    as_list,
    link_name,
    link_target,
    parse_note,
    task_kind,
)

STATUSES = ("planning", "active", "paused", "completed", "archived")
SHARING = ("open", "isolated")
CLOSED = {"completed", "archived"}
DUE_SOON_DAYS = 7
# Note types that are never offered as "related knowledge" for a project.
NOT_KNOWLEDGE = {"system", "conversation", "deck", "project"}
DOCUMENT_TYPES = {"source", "document", "paper"}
PRIORITIES = {"🔺": "highest", "⏫": "high", "🔼": "medium", "🔽": "low", "⏬": "lowest"}

_TASK_LINE = re.compile(r"^(\s*)([-*+])\s+\[([ xX/\-])\]\s?(.*)$")
_LIST_LINE = re.compile(r"^\s*[-*+]\s+(.*)$")
_BLOCK_ID = re.compile(r"\s+\^([A-Za-z0-9][A-Za-z0-9-]*)\s*$")
_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(?:[·:—–|-]\s*)?")
_DATE_FIELDS = re.compile(r"\s*(📅|⏳|🛫|➕|✅|❌)️?\s*(\d{4}-\d{2}-\d{2})")
_DV_FIELDS = re.compile(r"\s*\[(due|completion|created|start|scheduled|cancelled|id|dependsOn|priority)::\s*([^\]]*)\]")
_ID_FIELD = re.compile(r"\s*🆔️?\s*([A-Za-z0-9_-]+)")
_DEPENDS_FIELD = re.compile(r"\s*⛔️?\s*([A-Za-z0-9_-]+(?:\s*,\s*[A-Za-z0-9_-]+)*)")
_PRIORITY_FIELD = re.compile(r"\s*(🔺|⏫|🔼|🔽|⏬)️?")
_RECUR_FIELD = re.compile(r"\s*🔁️?\s*([^📅⏳🛫➕✅❌🆔⛔🔺⏫🔼🔽⏬^]*)")
_BOLD = re.compile(r"^\*\*(.+?)\*\*\s*(?:[—–:-]\s*)?(.*)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EMPTY_ITEM = re.compile(r"^\s*[-*+](?:\s+\[[ xX]\])?\s*$")


class ProjectError(ValueError):
    pass


def parse_task_text(raw: str) -> dict:
    """Split an Obsidian Tasks line into its words and its metadata (dates, id, dependencies, priority)."""
    text = _BLOCK_ID.sub("", raw)
    meta: dict[str, Any] = {"due": None, "done_on": None, "scheduled": None, "start": None, "created": None,
                            "id": None, "depends_on": [], "priority": None, "recurs": None}
    names = {"📅": "due", "✅": "done_on", "⏳": "scheduled", "🛫": "start", "➕": "created"}
    for m in _DATE_FIELDS.finditer(text):
        if m.group(1) in names:
            meta[names[m.group(1)]] = m.group(2)
    for m in _DV_FIELDS.finditer(text):
        key, value = m.group(1), m.group(2).strip()
        if key == "completion":
            meta["done_on"] = value
        elif key == "dependsOn":
            meta["depends_on"] += [v.strip() for v in value.split(",") if v.strip()]
        elif key in ("due", "scheduled", "start", "created", "id", "priority"):
            meta[key] = value or None
    m = _ID_FIELD.search(text)
    if m:
        meta["id"] = m.group(1)
    for m in _DEPENDS_FIELD.finditer(text):
        meta["depends_on"] += [v.strip() for v in m.group(1).split(",") if v.strip()]
    m = _PRIORITY_FIELD.search(text)
    if m:
        meta["priority"] = PRIORITIES[m.group(1)]
    m = _RECUR_FIELD.search(text)
    if m and m.group(1).strip():
        meta["recurs"] = m.group(1).strip()
    for pattern in (_DATE_FIELDS, _DV_FIELDS, _ID_FIELD, _DEPENDS_FIELD, _PRIORITY_FIELD, _RECUR_FIELD):
        text = pattern.sub("", text)
    meta["text"] = re.sub(r"\s+", " ", text).strip()
    return meta


def _clean_line(text: str) -> str:
    text = re.sub(r"[\r\n]+", " ", text or "").strip()
    return re.sub(r"\s+", " ", text)


def _check_date(value: str | None, what: str) -> str | None:
    if value in (None, ""):
        return None
    value = str(value).strip()
    if not _DATE.match(value):
        raise ProjectError(f"{what} must be a date written as YYYY-MM-DD.")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ProjectError(f"{what} is not a real date: {value}") from exc
    return value


class ProjectService:
    def __init__(self, app):
        self.app = app
        self._lock = threading.RLock()

    @property
    def db(self):
        return self.app.db

    # ------------------------------------------------------------------ lookup
    def resolve(self, ref: str | None):
        """A project by id, path, title, alias or file name (None when there is no such project)."""
        if not ref:
            return None
        ref = str(ref).strip()
        if ref.startswith("[[") and ref.endswith("]]"):
            ref = link_name(ref[2:-2])
        row = self.db.one("SELECT * FROM notes WHERE (id = ? OR path = ?) AND type = 'project'", (ref, ref))
        return row or self.app.notes.find_by_name(ref, types=("project",))

    def _row(self, ref: str):
        row = self.resolve(ref)
        if row is None:
            raise LookupError(f"No project called “{ref}”.")
        return row

    @staticmethod
    def _today(today: str | date | None) -> date:
        if isinstance(today, date):
            return today
        return date.fromisoformat(today) if today else utcnow().date()

    # ------------------------------------------------------------------ create
    def create(self, title: str, *, overview: str = "", objectives: list[str] | None = None,
               target: str | None = None, privacy: str | None = None, sharing: str = "open",
               domain: str | None = None, status: str = "active", actor: str = "user") -> dict:
        title = _clean_line(title)
        if not title:
            raise ProjectError("A project needs a name.")
        if len(title) > 120:
            raise ProjectError("Keep the project name under 120 characters.")
        if status not in STATUSES:
            raise ProjectError(f"Status must be one of: {', '.join(STATUSES)}.")
        if sharing not in SHARING:
            raise ProjectError("Sharing must be “open” or “isolated”.")
        target = _check_date(target, "The target date")
        if self.resolve(title) is not None:
            raise ProjectError(f"There is already a project called “{title}”.")
        today = utcnow().date().isoformat()
        objectives = [o for o in (_clean_line(x) for x in objectives or []) if o]
        overview = (overview or "").strip()
        body = ["## Overview", "", overview or "*What this project is for, in a few sentences.*", "",
                "## Objectives", *([f"- [ ] {o}" for o in objectives] or ["- [ ] "]), "",
                "## Milestones", "", "## Tasks", "", "## Decisions", "", "## Open Questions", "",
                "## Progress Log", f"- {today} · Project created", ""]
        fm = {"project_status": status, "started": today, "target": target,
              "sharing": sharing if sharing != "open" else None, "domain": domain}
        ref = self.app.notes.create(note_type="project", title=title, frontmatter=fm, body_prefix="\n".join(body),
                                    privacy=privacy, history=f"Project created by {actor}")
        self.app.sentinel.audit(actor, "project-created", ref.path, title)
        return self.dashboard(ref.id)

    # ------------------------------------------------------------------ reading
    def _parse(self, row):
        text, _ = self.app.fs.read_with_hash(row["path"])
        return parse_note(text, row["path"])

    def _sections(self, parsed) -> dict[str, list[tuple[int, str]]]:
        """Top-level list items of each level-2/3 section, keyed by normalised title."""
        lines = parsed.body.split("\n")
        out: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for sec in parsed.sections:
            if sec.level not in (2, 3):
                continue
            key = normalize_name(sec.title)
            for i in range(sec.start, sec.end):
                line = lines[i]
                if line.startswith((" ", "\t")):
                    continue
                m = _LIST_LINE.match(line)
                if m and m.group(1).strip():
                    out[key].append((i, line))
        return out

    @staticmethod
    def _overview(parsed) -> str:
        lines = parsed.body.split("\n")
        for sec in parsed.sections:
            if sec.level == 2 and normalize_name(sec.title) in ("overview", "summary", "about"):
                text = "\n".join(lines[sec.start:sec.end]).strip()
                if text.startswith("*") and text.endswith("*") and "What this project is for" in text:
                    return ""
                return text
        return parsed.summary or ""

    def _dated_items(self, entries: list[tuple[int, str]]) -> list[dict]:
        out = []
        for line_no, line in entries:
            content = _LIST_LINE.match(line).group(1)
            content = re.sub(r"^\[[ xX]\]\s*", "", content)
            bid = _BLOCK_ID.search(content)
            content = _BLOCK_ID.sub("", content).strip()
            m = _DATE_PREFIX.match(content)
            when = m.group(1) if m else None
            rest = content[m.end():] if m else content
            item = {"date": when, "text": rest.strip(), "line": line_no, "block_id": bid.group(1) if bid else None}
            bold = _BOLD.match(rest.strip())
            if bold:
                item["title"], item["rationale"] = bold.group(1).strip(), bold.group(2).strip()
            out.append(item)
        return out

    def _tasks(self, note_ids: list[str], today: date) -> list[dict]:
        if not note_ids:
            return []
        marks = ",".join("?" * len(note_ids))
        rows = self.db.query(
            f"SELECT t.*, n.title AS note_title, n.path AS note_path FROM tasks t JOIN notes n ON n.id = t.note_id "
            f"WHERE t.note_id IN ({marks}) ORDER BY t.note_id, t.line", tuple(note_ids))
        out = []
        for r in rows:
            meta = parse_task_text(r["text"])
            due = r["due"] or meta["due"]
            item = {"id": r["id"], "note_id": r["note_id"], "note_title": r["note_title"], "note_path": r["note_path"],
                    "kind": r["kind"] if "kind" in r.keys() else "task", "text": meta["text"] or r["text"],
                    "done": bool(r["done"]), "due": due, "done_on": r["completed"] if "completed" in r.keys() else None,
                    "priority": meta["priority"], "task_ref": meta["id"], "depends_on": meta["depends_on"],
                    "recurs": meta["recurs"], "line": r["line"]}
            item["done_on"] = item["done_on"] or meta["done_on"]
            item["overdue"] = bool(due and not item["done"] and due < today.isoformat())
            item["due_soon"] = bool(due and not item["done"] and not item["overdue"]
                                    and due <= (today + timedelta(days=DUE_SOON_DAYS)).isoformat())
            out.append(item)
        # Obsidian Tasks dependencies: a task is blocked while a task it depends on (⛔ id) is not done.
        by_ref = {t["task_ref"]: t for t in out if t["task_ref"]}
        for t in out:
            waiting = [by_ref[d] for d in t["depends_on"] if d in by_ref and not by_ref[d]["done"]]
            t["blocked_by"] = [{"id": w["id"], "text": w["text"]} for w in waiting]
            t["blocked"] = bool(waiting) and not t["done"]
        return out

    @staticmethod
    def _attached_task_notes(via: dict[str, set[str]], info: dict[str, dict]) -> list[str]:
        return [n for n, how in via.items() if "attached" in how and n in info
                and info[n]["type"] not in ("conversation", "project", "system")]

    def members(self, project_id: str) -> dict[str, set[str]]:
        """Notes associated with a project and how: attached, linked, backlink, conversation."""
        via: dict[str, set[str]] = defaultdict(set)
        for r in self.db.query("SELECT src_id FROM links WHERE dst_id = ? AND rel = 'relevant_to' AND kind = 'frontmatter'",
                               (project_id,)):
            via[r["src_id"]].add("attached")
        for r in self.db.query("SELECT DISTINCT dst_id FROM links WHERE src_id = ? AND dst_id IS NOT NULL "
                               "AND COALESCE(status, '') NOT IN ('rejected', 'retracted')", (project_id,)):
            via[r["dst_id"]].add("linked")
        for r in self.db.query("SELECT DISTINCT src_id FROM links WHERE dst_id = ? "
                               "AND NOT (rel = 'relevant_to' AND kind = 'frontmatter') "
                               "AND COALESCE(status, '') NOT IN ('rejected', 'retracted')", (project_id,)):
            via[r["src_id"]].add("backlink")
        for r in self.db.query("SELECT note_id FROM conversations WHERE project_id = ? AND note_id IS NOT NULL",
                               (project_id,)):
            via[r["note_id"]].add("conversation")
        via.pop(project_id, None)
        existing = self._existing(list(via))
        return {k: v for k, v in via.items() if k in existing}

    def _existing(self, ids: list[str]) -> set[str]:
        found: set[str] = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            found |= {r["id"] for r in self.db.query(f"SELECT id FROM notes WHERE id IN ({marks})", tuple(chunk))}
        return found

    def _notes(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for r in self.db.query(f"SELECT id, title, path, type, domain, status, privacy, summary, created, updated, "
                                   f"projects FROM notes WHERE id IN ({marks})", tuple(chunk)):
                out[r["id"]] = dict(r)
        return out

    def _dependencies(self, project_id: str) -> dict:
        """Oriented prerequisite_for edges around the project (``requires::`` is the inverse spelling)."""
        rows = self.db.query(
            "SELECT l.src_id, l.dst_id, l.reversed, l.line, l.dst_name FROM links l WHERE l.kind = 'relation' "
            "AND l.rel = 'prerequisite_for' AND (l.src_id = ? OR l.dst_id = ?) "
            "AND COALESCE(l.status, '') NOT IN ('rejected', 'retracted')", (project_id, project_id))
        needs, enables, unresolved = [], [], []
        for r in rows:
            if r["dst_id"] is None:
                unresolved.append(r["dst_name"])
                continue
            first, second = (r["dst_id"], r["src_id"]) if r["reversed"] else (r["src_id"], r["dst_id"])
            if second == project_id:
                needs.append(first)
            elif first == project_id:
                enables.append(second)
        info = self._notes(list(dict.fromkeys(needs + enables)))
        learning = getattr(self.app, "learning", None)

        def describe(nid: str) -> dict | None:
            n = info.get(nid)
            if not n:
                return None
            item = {"id": nid, "title": n["title"], "type": n["type"], "path": n["path"]}
            if n["type"] == "project":
                fm_status = self.db.scalar("SELECT status FROM projects WHERE id = ?", (nid,)) or "active"
                item["project_status"] = fm_status
                item["satisfied"] = fm_status in CLOSED
            elif learning is not None:
                try:
                    m = learning.mastery_of(nid)
                    item["mastery"] = m.get("level")
                    item["satisfied"] = m.get("level") == "strong"
                except (LookupError, ValueError):
                    item["mastery"] = None
                    item["satisfied"] = None
            return item

        return {"requires": [d for d in (describe(n) for n in dict.fromkeys(needs)) if d],
                "enables": [d for d in (describe(n) for n in dict.fromkeys(enables)) if d],
                "unresolved": sorted(set(unresolved))}

    def dashboard(self, ref: str, *, today: str | date | None = None) -> dict:
        row = self._row(ref)
        day = self._today(today)
        pid = row["id"]
        fm = loads(row["frontmatter"], {}) or {}
        parsed = self._parse(row)
        sections = self._sections(parsed)
        via = self.members(pid)
        info = self._notes(list(via))

        # Tasks come from the project note and the notes attached to it, never from linked notes (which can
        # be other projects or reference material).
        tasks = self._tasks([pid, *self._attached_task_notes(via, info)], day)
        own = [t for t in tasks if t["note_id"] == pid]
        objectives = [t for t in own if t["kind"] == "objective"]
        milestones = [t for t in own if t["kind"] == "milestone"]
        todo = [t for t in tasks if t["kind"] == "task"]
        if not objectives:  # objectives written as plain list items
            objectives = [{"text": parse_task_text(_LIST_LINE.match(line).group(1))["text"], "done": False,
                           "line": n, "kind": "objective"} for n, line in sections.get("objectives", [])]
        objectives = [o for o in objectives if o["text"]]
        milestones.sort(key=lambda m: (m["done"], m["due"] or "9999", m["line"]))
        todo.sort(key=lambda t: (t["done"], not t["overdue"], t["due"] or "9999", t["note_id"] != pid, t["line"]))

        questions = [dict(r) for r in self.db.query(
            "SELECT q.id, q.note_id, q.text, q.answered, n.title AS note_title FROM questions q "
            "JOIN notes n ON n.id = q.note_id WHERE q.note_id = ? ORDER BY q.answered, q.line", (pid,))]
        attached_ids = [n for n, how in via.items() if "attached" in how and info[n]["type"] not in ("conversation",)]
        if attached_ids:
            marks = ",".join("?" * len(attached_ids))
            questions += [dict(r) for r in self.db.query(
                f"SELECT q.id, q.note_id, q.text, q.answered, n.title AS note_title FROM questions q "
                f"JOIN notes n ON n.id = q.note_id WHERE q.note_id IN ({marks}) AND q.answered = 0 "
                f"ORDER BY n.title, q.line LIMIT 50", tuple(attached_ids))]

        conv_ids = {r["id"]: dict(r) for r in self.db.query(
            "SELECT id, title, created, updated, note_id, agent, private FROM conversations WHERE project_id = ? "
            "AND archived = 0 ORDER BY updated DESC LIMIT 50", (pid,))}
        conversations = list(conv_ids.values())
        known_conv_notes = {c["note_id"] for c in conversations if c["note_id"]}
        for nid in via:
            n = info[nid]
            if n["type"] == "conversation" and nid not in known_conv_notes:
                conversations.append({"id": nid, "title": n["title"], "created": n["created"], "updated": n["updated"],
                                      "note_id": nid, "agent": None, "private": 0})

        # Concepts discussed in the project's conversations count as associated knowledge too (one hop).
        conv_note_ids = [c["note_id"] for c in conversations if c.get("note_id")]
        discussed: dict[str, set[str]] = defaultdict(set)
        if conv_note_ids:
            marks = ",".join("?" * len(conv_note_ids))
            for r in self.db.query(f"SELECT DISTINCT src_id, dst_id FROM links WHERE src_id IN ({marks}) "
                                   f"AND dst_id IS NOT NULL", tuple(conv_note_ids)):
                discussed[r["dst_id"]].add("discussed")
            # Notes created in a project conversation point back to it through their origin.
            for r in self.db.query(f"SELECT id FROM notes WHERE origin IN ({marks})", tuple(conv_note_ids)):
                discussed[r["id"]].add("discovered")
        extra = self._notes([n for n in discussed if n not in info and n != pid])
        info.update(extra)
        for nid, how in discussed.items():
            if nid != pid and nid in info:
                via.setdefault(nid, set()).update(how)

        learning = getattr(self.app, "learning", None)
        knowledge, documents = [], []
        for nid, how in via.items():
            n = info.get(nid)
            if not n or n["type"] in ("conversation", "system", "project"):
                continue
            entry = {"id": nid, "title": n["title"], "type": n["type"], "path": n["path"], "domain": n["domain"],
                     "status": n["status"], "privacy": n["privacy"], "updated": n["updated"], "via": sorted(how),
                     "attached": "attached" in how}
            if n["type"] in DOCUMENT_TYPES:
                documents.append(entry)
            elif n["type"] != "deck":
                knowledge.append(entry)
        rank = {"attached": 0, "linked": 1, "backlink": 2, "discovered": 3, "discussed": 4, "conversation": 5}
        knowledge.sort(key=lambda e: (min(rank.get(v, 9) for v in e["via"]), e["title"].lower()))
        documents.sort(key=lambda e: (not e["attached"], e["title"].lower()))
        if learning is not None:
            for entry in knowledge[:40]:
                try:
                    m = learning.mastery_of(entry["id"])
                    entry["mastery"] = m.get("level")
                except (LookupError, ValueError):
                    entry["mastery"] = None
        other_projects = self._other_projects(pid, [k["id"] for k in knowledge])

        decisions = self._dated_items(sections.get("decisions", []))
        log = self._dated_items(sections.get("progress log", []) or sections.get("progress", [])
                                or sections.get("log", []))
        status = fm.get("project_status") or fm.get("status") or "active"
        milestones_done = sum(1 for m in milestones if m["done"])
        tasks_done = sum(1 for t in todo if t["done"])
        progress = {
            "tasks": {"done": tasks_done, "total": len(todo),
                      "open": len(todo) - tasks_done, "overdue": sum(1 for t in todo if t["overdue"]),
                      "due_soon": sum(1 for t in todo if t["due_soon"]), "blocked": sum(1 for t in todo if t["blocked"])},
            "milestones": {"done": milestones_done, "total": len(milestones),
                           "next": next(({"text": m["text"], "due": m["due"], "overdue": m["overdue"]}
                                         for m in milestones if not m["done"]), None)},
            "objectives": {"done": sum(1 for o in objectives if o.get("done")), "total": len(objectives)},
            "percent": self._percent(milestones, todo),
            "basis": ("milestones reached" if milestones else "tasks done" if todo else None),
        }
        activity = self._activity(pid, row, decisions, log, milestones, todo, info, via, conversations)
        target = fm.get("target")
        return {
            "id": pid, "title": row["title"], "path": row["path"], "status": status,
            "sharing": fm.get("sharing") or "open", "privacy": row["privacy"], "domain": row["domain"],
            "started": fm.get("started") or (row["created"] or "")[:10], "target": target,
            "days_left": (date.fromisoformat(str(target)) - day).days if target and _DATE.match(str(target)) else None,
            "overview": self._overview(parsed), "objectives": objectives, "milestones": milestones, "tasks": todo,
            "decisions": decisions, "questions": questions, "progress_log": log, "progress": progress,
            "knowledge": knowledge, "documents": documents, "conversations": conversations,
            "dependencies": self._dependencies(pid), "shared_with": other_projects, "activity": activity,
            "today": day.isoformat(),
        }

    @staticmethod
    def _percent(milestones: list[dict], tasks: list[dict]) -> int | None:
        basis = milestones or tasks
        if not basis:
            return None
        return round(100 * sum(1 for x in basis if x["done"]) / len(basis))

    def _other_projects(self, pid: str, note_ids: list[str]) -> list[dict]:
        """Other projects that use the same notes: knowledge shared between projects, not copied."""
        if not note_ids:
            return []
        marks = ",".join("?" * len(note_ids))
        rows = self.db.query(
            f"SELECT l.dst_id AS project_id, p.title, COUNT(DISTINCT l.src_id) AS shared, "
            f"GROUP_CONCAT(DISTINCT n.title) AS titles FROM links l JOIN notes p ON p.id = l.dst_id AND p.type = 'project' "
            f"JOIN notes n ON n.id = l.src_id WHERE l.rel = 'relevant_to' AND l.kind = 'frontmatter' "
            f"AND l.src_id IN ({marks}) AND l.dst_id != ? GROUP BY l.dst_id ORDER BY shared DESC LIMIT 10",
            (*note_ids, pid))
        return [{"id": r["project_id"], "title": r["title"], "shared": r["shared"],
                 "examples": sorted((r["titles"] or "").split(","))[:5]} for r in rows]

    def _activity(self, pid, row, decisions, log, milestones, tasks, info, via, conversations) -> list[dict]:
        events = []
        for d in decisions:
            if d["date"]:
                events.append({"date": d["date"], "kind": "decision", "text": d.get("title") or d["text"]})
        reached = {(m["done_on"], f"Milestone reached: {m['text']}") for m in milestones if m["done"] and m["done_on"]}
        for entry in log:
            # The log line SYNAPSE writes when a milestone is ticked is shown once, as the milestone itself.
            if entry["date"] and (entry["date"], entry["text"]) not in reached:
                events.append({"date": entry["date"], "kind": "progress", "text": entry["text"]})
        for m in milestones:
            if m["done"] and m["done_on"]:
                events.append({"date": m["done_on"], "kind": "milestone", "text": m["text"]})
        for t in tasks:
            if t["done"] and t["done_on"]:
                events.append({"date": t["done_on"], "kind": "task", "text": t["text"]})
        for c in conversations[:20]:
            events.append({"date": (c.get("created") or "")[:10], "kind": "conversation", "text": c.get("title") or ""})
        for nid, how in via.items():
            n = info.get(nid)
            if n and "attached" in how and n["type"] != "conversation" and n.get("updated"):
                events.append({"date": str(n["updated"])[:10], "kind": "note", "text": f"{n['title']} updated"})
        events = [e for e in events if e["date"]]
        events.sort(key=lambda e: e["date"], reverse=True)
        return events[:40]

    def list(self, *, status: str | None = None, include_closed: bool = True, today: str | date | None = None) -> list[dict]:
        day = self._today(today).isoformat()
        rows = self.db.query("SELECT n.id, n.title, n.path, n.privacy, n.updated, n.frontmatter, p.status FROM notes n "
                             "LEFT JOIN projects p ON p.id = n.id WHERE n.type = 'project' ORDER BY n.title")
        counts: dict[str, dict] = defaultdict(lambda: defaultdict(int))
        task_rows = self.db.query(
            "SELECT t.note_id AS project_id, t.kind, t.done, t.due FROM tasks t JOIN notes p ON p.id = t.note_id "
            "WHERE p.type = 'project' "
            "UNION ALL "
            "SELECT a.project_id, t.kind, t.done, t.due FROM (SELECT DISTINCT l.dst_id AS project_id, l.src_id AS note_id "
            "  FROM links l JOIN notes p ON p.id = l.dst_id AND p.type = 'project' "
            "  JOIN notes s ON s.id = l.src_id AND s.type NOT IN ('conversation', 'project', 'system') "
            "  WHERE l.rel = 'relevant_to' AND l.kind = 'frontmatter') a JOIN tasks t ON t.note_id = a.note_id")
        for r in task_rows:
            c = counts[r["project_id"]]
            c[f"{r['kind']}_total"] += 1
            if r["done"]:
                c[f"{r['kind']}_done"] += 1
            elif r["due"] and r["due"] < day:
                c[f"{r['kind']}_overdue"] += 1
        attached = {r["dst_id"]: r["n"] for r in self.db.query(
            "SELECT dst_id, COUNT(DISTINCT src_id) AS n FROM links WHERE rel = 'relevant_to' AND kind = 'frontmatter' "
            "AND dst_id IS NOT NULL GROUP BY dst_id")}
        convs = {r["project_id"]: (r["n"], r["last"]) for r in self.db.query(
            "SELECT project_id, COUNT(*) AS n, MAX(updated) AS last FROM conversations WHERE project_id IS NOT NULL "
            "GROUP BY project_id")}
        out = []
        for r in rows:
            fm = loads(r["frontmatter"], {}) or {}
            st = r["status"] or fm.get("project_status") or "active"
            if status and st != status:
                continue
            if not include_closed and st in CLOSED:
                continue
            c = counts.get(r["id"], {})
            n_conv, last_conv = convs.get(r["id"], (0, None))
            milestones_total = c.get("milestone_total", 0)
            tasks_total = c.get("task_total", 0)
            basis_total = milestones_total or tasks_total
            basis_done = c.get("milestone_done", 0) if milestones_total else c.get("task_done", 0)
            out.append({
                "id": r["id"], "title": r["title"], "path": r["path"], "status": st, "privacy": r["privacy"],
                "sharing": fm.get("sharing") or "open", "target": fm.get("target"),
                "tasks": {"total": tasks_total, "done": c.get("task_done", 0), "overdue": c.get("task_overdue", 0)},
                "milestones": {"total": milestones_total, "done": c.get("milestone_done", 0),
                               "overdue": c.get("milestone_overdue", 0)},
                "notes": attached.get(r["id"], 0), "conversations": n_conv,
                "percent": round(100 * basis_done / basis_total) if basis_total else None,
                "last_activity": max(filter(None, [str(r["updated"] or ""), str(last_conv or "")]), default=None),
            })
        order = {s: i for i, s in enumerate(STATUSES)}
        out.sort(key=lambda p: p["last_activity"] or "", reverse=True)
        out.sort(key=lambda p: order.get(p["status"], 9))
        return out

    def agenda(self, *, days: int = 14, today: str | date | None = None, limit: int = 100) -> dict:
        """Open tasks and milestones across every active project: overdue first, then by due date."""
        day = self._today(today)
        horizon = (day + timedelta(days=days)).isoformat()
        active = [p for p in self.list(today=day) if p["status"] in ("active", "planning")]
        items = []
        for p in active:
            via = self.members(p["id"])
            info = self._notes(list(via))
            for t in self._tasks([p["id"], *self._attached_task_notes(via, info)], day):
                if t["done"] or t["kind"] == "objective":
                    continue
                if t["due"] and t["due"] > horizon:
                    continue
                items.append({**t, "project_id": p["id"], "project_title": p["title"]})
        items.sort(key=lambda t: (not t["overdue"], t["due"] or "9999", t["blocked"], t["project_title"]))
        return {"today": day.isoformat(), "until": horizon, "items": items[:limit],
                "overdue": sum(1 for t in items if t["overdue"]), "undated": sum(1 for t in items if not t["due"])}

    # ------------------------------------------------------------------ writing
    def _patch(self, row, mutate, *, history: str | None = None, actor: str = "user"):
        return self.app.notes.patch(row["id"], mutate, actor=actor, history=history)

    @staticmethod
    def _section_block(doc: NoteDocument, title: str):
        sec = doc.find_titled_section(title, 2) or doc.find_titled_section(title, 3)
        return sec

    def _append(self, doc: NoteDocument, title: str, line: str, *, aliases: tuple[str, ...] = ()) -> None:
        sec = None
        for name in (title, *aliases):
            sec = self._section_block(doc, name)
            if sec:
                break
        if sec is None:
            doc.append_to_titled_section(title, [line])
            return
        for i in range(sec.start, sec.end):
            if _EMPTY_ITEM.match(doc.lines[i]):
                doc.lines[i] = line  # replace the template's empty placeholder item
                return
        insert = sec.end
        while insert > sec.start and doc.lines[insert - 1].strip() == "":
            insert -= 1
        doc.lines[insert:insert] = [line]
        after = insert + 1
        if after < len(doc.lines) and doc.lines[after].lstrip().startswith("#"):
            doc.lines.insert(after, "")

    def add_task(self, ref: str, text: str, *, due: str | None = None, priority: str | None = None,
                 kind: str = "task", actor: str = "user") -> dict:
        row = self._row(ref)
        text = _clean_line(text)
        if not text:
            raise ProjectError("The task is empty.")
        if len(text) > 500:
            raise ProjectError("Keep a task under 500 characters; put details in a linked note.")
        due = _check_date(due, "The due date")
        if kind not in ("task", "milestone", "objective"):
            raise ProjectError("kind must be task, milestone or objective.")
        marks = {v: k for k, v in PRIORITIES.items()}
        if priority and priority not in marks:
            raise ProjectError(f"Priority must be one of: {', '.join(marks)}.")
        line = f"- [ ] {text}" + (f" {marks[priority]}" if priority else "") + (f" 📅 {due}" if due else "")
        title = {"task": "Tasks", "milestone": "Milestones", "objective": "Objectives"}[kind]
        aliases = ("Goals",) if kind == "objective" else ()
        self._patch(row, lambda doc: self._append(doc, title, line, aliases=aliases), actor=actor)
        return {"project": row["id"], "kind": kind, "text": text, "due": due}

    def add_milestone(self, ref: str, text: str, *, due: str | None = None, actor: str = "user") -> dict:
        return self.add_task(ref, text, due=due, kind="milestone", actor=actor)

    def add_objective(self, ref: str, text: str, *, actor: str = "user") -> dict:
        return self.add_task(ref, text, kind="objective", actor=actor)

    def set_task_done(self, task_id: str, done: bool = True, *, today: str | date | None = None,
                      actor: str = "user") -> dict:
        """Tick (or untick) a checkbox in whichever note holds it, writing the Obsidian Tasks ✅ date."""
        row = self.db.one("SELECT t.*, n.type AS note_type FROM tasks t JOIN notes n ON n.id = t.note_id WHERE t.id = ?",
                          (task_id,))
        if row is None:
            raise LookupError("No such task; refresh the project and try again.")
        stamp = self._today(today).isoformat()
        wanted = row["text"]
        state: dict[str, Any] = {}

        def mutate(doc: NoteDocument):
            idx = None
            candidates = [row["line"]] if row["line"] is not None else []
            candidates += [i for i in range(len(doc.lines)) if i != row["line"]]
            for i in candidates:
                if 0 <= i < len(doc.lines):
                    m = _TASK_LINE.match(doc.lines[i])
                    if m and _BLOCK_ID.sub("", m.group(4)).strip() == _BLOCK_ID.sub("", wanted).strip():
                        idx = i
                        break
            if idx is None:
                raise LookupError("That task was changed or removed since SYNAPSE last read the note; refresh and retry.")
            m = _TASK_LINE.match(doc.lines[idx])
            indent, bullet, mark, content = m.groups()
            is_done = mark.lower() == "x"
            state["was"] = is_done
            if is_done == done:
                return False
            bid = _BLOCK_ID.search(content)
            body = _BLOCK_ID.sub("", content).rstrip()
            body = DONE_DATE_RE.sub("", body).rstrip()
            if done:
                body += f" ✅ {stamp}"
            doc.lines[idx] = f"{indent}{bullet} [{'x' if done else ' '}] {body}" + (f" ^{bid.group(1)}" if bid else "")
            state["text"] = parse_task_text(body)["text"]
            state["kind"] = task_kind_for(doc, idx)
            return True

        result = self.app.notes.patch(row["note_id"], mutate, actor=actor)
        out = {"task": task_id, "note_id": row["note_id"], "done": done, "changed": result.changed,
               "text": state.get("text") or parse_task_text(wanted)["text"]}
        if result.changed and row["note_type"] == "project" and state.get("kind") == "milestone":
            verb = "Milestone reached" if done else "Milestone reopened"
            self.log_progress(row["note_id"], f"{verb}: {out['text']}", today=stamp, actor=actor)
        return out

    def add_decision(self, ref: str, decision: str, *, rationale: str = "", today: str | date | None = None,
                     actor: str = "user") -> dict:
        from ..util import new_block_id

        row = self._row(ref)
        decision = _clean_line(decision).strip("*")
        rationale = _clean_line(rationale)
        if not decision:
            raise ProjectError("Write down what was decided.")
        stamp = self._today(today).isoformat()
        bid = new_block_id("d")
        line = f"- {stamp} · **{decision}**" + (f" — {rationale}" if rationale else "") + f" ^{bid}"
        self._patch(row, lambda doc: self._append(doc, "Decisions", line), actor=actor)
        return {"project": row["id"], "date": stamp, "decision": decision, "rationale": rationale, "block_id": bid}

    def log_progress(self, ref: str, text: str, *, today: str | date | None = None, actor: str = "user") -> dict:
        row = self._row(ref)
        text = _clean_line(text)
        if not text:
            raise ProjectError("The progress entry is empty.")
        stamp = self._today(today).isoformat()
        line = f"- {stamp} · {text}"
        self._patch(row, lambda doc: self._append(doc, "Progress Log", line, aliases=("Progress", "Log")), actor=actor)
        return {"project": row["id"], "date": stamp, "text": text}

    def add_question(self, ref: str, text: str, *, actor: str = "user") -> dict:
        row = self._row(ref)
        text = _clean_line(text)
        if not text:
            raise ProjectError("The question is empty.")
        state = {}

        def mutate(doc: NoteDocument):
            qid, created = doc.add_question(text)
            state.update(qid=qid, created=created)
            return created

        self._patch(row, mutate, actor=actor)
        return {"project": row["id"], "question": text, "block_id": state.get("qid"), "created": state.get("created")}

    def set_status(self, ref: str, status: str, *, note: str = "", actor: str = "user") -> dict:
        row = self._row(ref)
        if status not in STATUSES:
            raise ProjectError(f"Status must be one of: {', '.join(STATUSES)}.")
        fm = loads(row["frontmatter"], {}) or {}
        before = fm.get("project_status") or fm.get("status") or "active"
        if before == status:
            return {"project": row["id"], "status": status, "changed": False}
        stamp = utcnow().date().isoformat()
        line = f"- {stamp} · Status: {before} → {status}" + (f" — {_clean_line(note)}" if note else "")

        def mutate(doc: NoteDocument):
            doc.set_fm("project_status", status)
            if status == "completed":
                doc.set_fm("finished", stamp)
            self._append(doc, "Progress Log", line, aliases=("Progress", "Log"))

        self._patch(row, mutate, actor=actor)
        self.app.sentinel.audit(actor, "project-status", row["path"], f"{before} -> {status}")
        return {"project": row["id"], "status": status, "previous": before, "changed": True}

    def update(self, ref: str, *, overview: str | None = None, target: str | None = None, sharing: str | None = None,
               actor: str = "user") -> dict:
        row = self._row(ref)
        if sharing is not None and sharing not in SHARING:
            raise ProjectError("Sharing must be “open” or “isolated”.")
        target_value = _check_date(target, "The target date") if target else None

        def mutate(doc: NoteDocument):
            if overview is not None:
                text = overview.strip()
                doc.replace_titled_section("Overview", text.split("\n") if text else [])
            if target is not None:
                if target_value:
                    doc.set_fm("target", target_value)
                else:
                    doc.del_fm("target")
            if sharing is not None:
                if sharing == "open":
                    doc.del_fm("sharing")
                else:
                    doc.set_fm("sharing", sharing)

        self._patch(row, mutate, actor=actor)
        if sharing is not None:
            self.app.sentinel.audit(actor, "project-sharing", row["path"], sharing)
        return self.dashboard(row["id"])

    def add_dependency(self, ref: str, target: str, *, actor: str = "user") -> dict:
        """Record that the project needs a concept or another project first (``requires:: [[X]]``)."""
        row = self._row(ref)
        other = self.app.notes.find_by_name(target) or self.db.one("SELECT * FROM notes WHERE id = ? OR path = ?",
                                                                   (target, target))
        if other is None:
            raise LookupError(f"No note called “{target}”.")
        if other["id"] == row["id"]:
            raise ProjectError("A project cannot depend on itself.")
        name = link_target(other["path"])
        self._patch(row, lambda doc: doc.add_relation("requires", name, status="user"), actor=actor)
        return {"project": row["id"], "requires": {"id": other["id"], "title": other["title"]}}

    def remove_dependency(self, ref: str, target: str, *, actor: str = "user") -> dict:
        row = self._row(ref)
        other = self.app.notes.find_by_name(target)
        name = link_target(other["path"]) if other else target
        removed = {"n": 0}

        def mutate(doc: NoteDocument):
            removed["n"] = doc.remove_relation("requires", name) + doc.remove_relation("depends_on", name)
            return removed["n"] > 0

        self._patch(row, mutate, actor=actor)
        return {"project": row["id"], "removed": removed["n"]}

    # ------------------------------------------------------------------ sharing knowledge
    def attach(self, ref: str, note_ref: str, *, actor: str = "user") -> dict:
        """Make a note part of a project by adding the project to the note's own ``projects`` list (no copy)."""
        row = self._row(ref)
        note = self._note_row(note_ref)
        if note["id"] == row["id"]:
            raise ProjectError("A project cannot be attached to itself.")
        if note["type"] == "system":
            raise ProjectError("System notes cannot be attached to a project.")
        link = f"[[{link_target(row['path'])}]]"
        current = [str(p) for p in as_list((loads(note["frontmatter"], {}) or {}).get("projects"))]
        if any(self._points_to(p, row) for p in current):
            return {"project": row["id"], "note": note["id"], "changed": False}
        self.app.notes.patch(note["id"], lambda doc: doc.add_fm_list("projects", [link]), actor=actor)
        return {"project": row["id"], "note": note["id"], "title": note["title"], "changed": True}

    def detach(self, ref: str, note_ref: str, *, actor: str = "user") -> dict:
        row = self._row(ref)
        note = self._note_row(note_ref)
        state = {"changed": False}

        def mutate(doc: NoteDocument):
            changed = False
            for key in ("projects", "project"):
                values = as_list(doc.frontmatter.get(key))
                keep = [v for v in values if not self._points_to(str(v), row)]
                if len(keep) != len(values):
                    changed = True
                    if keep:
                        doc.set_fm(key, keep if key == "projects" else keep[0])
                    else:
                        doc.del_fm(key)
            state["changed"] = changed
            return changed

        self.app.notes.patch(note["id"], mutate, actor=actor)
        return {"project": row["id"], "note": note["id"], "changed": state["changed"]}

    def _note_row(self, ref: str):
        try:
            return self.app.notes.get_row(ref)
        except LookupError:
            row = self.app.notes.find_by_name(ref)
            if row is None:
                raise LookupError(f"No note called “{ref}”.") from None
            return row

    def _points_to(self, value: str, project_row) -> bool:
        value = value.strip()
        name = link_name(value[2:-2]) if value.startswith("[[") and value.endswith("]]") else value
        if name == project_row["id"]:
            return True
        names = {normalize_name(project_row["title"]), normalize_name(link_target(project_row["path"]))}
        names |= {normalize_name(a) for a in as_list((loads(project_row["frontmatter"], {}) or {}).get("aliases"))}
        return normalize_name(name) in names

    def related_knowledge(self, ref: str, *, limit: int = 15) -> list[dict]:
        """Notes elsewhere in the vault that this project could draw on, with the reason for each suggestion."""
        row = self._row(ref)
        pid = row["id"]
        via = self.members(pid)
        members = set(via) | {pid}
        hidden, _ = self.hidden_scope(pid)
        scores: dict[str, float] = defaultdict(float)
        reasons: dict[str, list[str]] = defaultdict(list)
        info = self._notes(list(members))

        # 1. Typed relationships of the project's knowledge notes.
        seeds = [n for n in members if info.get(n, {}).get("type") not in ("conversation", "system")]
        if seeds:
            marks = ",".join("?" * len(seeds))
            rows = self.db.query(
                f"SELECT l.src_id, l.dst_id, l.rel, l.kind, s.title AS src_title, d.title AS dst_title FROM links l "
                f"JOIN notes s ON s.id = l.src_id JOIN notes d ON d.id = l.dst_id WHERE l.dst_id IS NOT NULL "
                f"AND (l.src_id IN ({marks}) OR l.dst_id IN ({marks})) "
                f"AND COALESCE(l.status, '') NOT IN ('rejected', 'retracted')", (*seeds, *seeds))
            for r in rows:
                inside, outside = (r["src_id"], r["dst_id"]) if r["src_id"] in members else (r["dst_id"], r["src_id"])
                if outside in members:
                    continue
                weight = 1.0 if r["kind"] == "relation" else 0.45
                if r["rel"] in ("mentions", "relevant_to", "discovered_through"):
                    weight = 0.25
                scores[outside] += weight
                near = r["src_title"] if inside == r["src_id"] else r["dst_title"]
                label = r["rel"].replace("_", " ") if r["kind"] == "relation" else "linked"
                reasons[outside].append(f"{label} — [[{near}]]")

        # 2. What the project is about, matched against the whole vault.
        parsed = self._parse(row)
        sections = self._sections(parsed)
        about = " ".join([row["title"], self._overview(parsed)[:400],
                          *[parse_task_text(_LIST_LINE.match(line).group(1))["text"]
                            for _, line in sections.get("objectives", [])][:6]])
        about = re.sub(r"[*_`#>\[\]]", " ", about)
        try:
            found = self.app.search.search(about, limit=25, expand=False)["results"]
        except Exception:  # noqa: BLE001 - search is a bonus signal here
            found = []
        for rank, hit in enumerate(found):
            if hit["id"] in members:
                continue
            scores[hit["id"]] += max(0.15, 0.9 - rank * 0.05) * float(hit.get("score") or 0.5)
            reasons[hit["id"]].append("matches the project's overview and objectives")

        # 3. Notes other projects use alongside this project's notes.
        if seeds:
            marks = ",".join("?" * len(seeds))
            peers = [r["dst_id"] for r in self.db.query(
                f"SELECT DISTINCT dst_id FROM links WHERE rel = 'relevant_to' AND kind = 'frontmatter' AND dst_id != ? "
                f"AND src_id IN ({marks}) AND dst_id IS NOT NULL", (pid, *seeds))]
            for peer in peers:
                if peer in hidden:
                    continue
                title = self.db.scalar("SELECT title FROM notes WHERE id = ?", (peer,))
                for r in self.db.query("SELECT src_id FROM links WHERE rel = 'relevant_to' AND kind = 'frontmatter' "
                                       "AND dst_id = ?", (peer,)):
                    if r["src_id"] not in members:
                        scores[r["src_id"]] += 0.35
                        reasons[r["src_id"]].append(f"used in project [[{title}]] alongside notes of this one")

        candidates = self._notes([n for n in scores if n not in hidden and n not in members])
        out = []
        for nid, n in candidates.items():
            if n["type"] in NOT_KNOWLEDGE:
                continue
            out.append({"id": nid, "title": n["title"], "type": n["type"], "path": n["path"], "domain": n["domain"],
                        "status": n["status"], "score": round(scores[nid], 3),
                        "reasons": list(dict.fromkeys(reasons[nid]))[:4]})
        out.sort(key=lambda x: (-x["score"], x["title"].lower()))
        return out[:limit]

    def hidden_scope(self, context_project: str | None) -> tuple[set[str], set[str]]:
        """Notes and conversations that belong only to isolated projects other than ``context_project``.

        They are left out of what SYNAPSE gives the AI as context; the user still sees them in search.
        """
        isolated = {r["id"] for r in self.db.query(
            "SELECT id FROM notes WHERE type = 'project' AND json_extract(frontmatter, '$.sharing') = 'isolated'")}
        isolated.discard(context_project or "")
        if not isolated:
            return set(), set()
        project_ids = {r["id"] for r in self.db.query("SELECT id FROM notes WHERE type = 'project'")}
        belongs: dict[str, set[str]] = defaultdict(set)
        for r in self.db.query("SELECT src_id, dst_id FROM links WHERE rel = 'relevant_to' AND kind = 'frontmatter' "
                               "AND dst_id IS NOT NULL"):
            if r["dst_id"] in project_ids:
                belongs[r["src_id"]].add(r["dst_id"])
        hidden = set(isolated)
        hidden |= {nid for nid, projects in belongs.items() if projects and projects <= isolated}
        marks = ",".join("?" * len(isolated))
        conversations = set()
        for r in self.db.query(f"SELECT id, note_id FROM conversations WHERE project_id IN ({marks})", tuple(isolated)):
            conversations.add(r["id"])
            if r["note_id"]:
                hidden.add(r["note_id"])
        hidden.discard(context_project or "")
        return hidden, conversations

    def brief(self, ref: str, *, max_chars: int = 1800) -> str:
        """A compact description of the project for the AI's context: status, objectives, next steps, decisions."""
        d = self.dashboard(ref)
        lines = [f"Project “{d['title']}” — status {d['status']}"
                 + (f", target date {d['target']}" if d["target"] else "") + "."]
        if d["overview"]:
            lines.append("Overview: " + truncate(re.sub(r"\s+", " ", d["overview"]), 500))
        if d["objectives"]:
            lines.append("Objectives: " + "; ".join(o["text"] for o in d["objectives"][:6]))
        open_ms = [m for m in d["milestones"] if not m["done"]][:4]
        if open_ms:
            lines.append("Next milestones: " + "; ".join(m["text"] + (f" (due {m['due']})" if m["due"] else "")
                                                         for m in open_ms))
        open_tasks = [t for t in d["tasks"] if not t["done"]][:6]
        if open_tasks:
            lines.append("Open tasks: " + "; ".join(t["text"] for t in open_tasks))
        if d["decisions"]:
            lines.append("Decisions so far: " + "; ".join(
                (x.get("title") or x["text"]) + (f" ({x['date']})" if x["date"] else "") for x in d["decisions"][-5:]))
        open_q = [q["text"] for q in d["questions"] if not q["answered"]][:5]
        if open_q:
            lines.append("Open questions: " + "; ".join(open_q))
        return truncate("\n".join(lines), max_chars)


def task_kind_for(doc: NoteDocument, idx: int) -> str:
    return task_kind(doc.sections(), idx)


__all__ = ["ProjectService", "ProjectError", "parse_task_text", "STATUSES", "SHARING"]
