"""Export the knowledge base in open, documented formats (Markdown, JSON, CSV and GraphML) as one ZIP file.

This is the "take my knowledge anywhere" export: it needs nothing from SYNAPSE to be read. (To move a whole
installation to another computer, use a backup archive instead: ``synapse backup archive``.)

Privacy: notes above ``max_privacy`` are left out of every format, together with their claims, sources,
memories, conversations and attachments, and relations pointing at them are dropped (their names would reveal
them). By default everything except *Restricted* material is exported; restricted notes need an explicit
``max_privacy="restricted"``.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from . import __version__
from .config import PRIVACY_ORDER, privacy_rank
from .schema import relation_info
from .util import iso
from .vault.markdown import split_frontmatter

Progress = Callable[..., None]
FORMATS = ("markdown", "json", "csv", "graphml")
SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules", ".synapse"}
WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#\n]+)(#[^\[\]|\n]*)?(\|[^\[\]\n]*)?\]\]")


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _link_name(name: str) -> str:
    """``folder/file.pdf#page=2|p. 2`` → ``file.pdf``."""
    return PurePosixPath(name.split("|", 1)[0].split("#", 1)[0].strip()).name.casefold()


class _Zip:
    def __init__(self, zf: zipfile.ZipFile, root: str):
        self.zf, self.root = zf, root

    def text(self, name: str, text: str) -> None:
        self.zf.writestr(f"{self.root}/{name}", text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

    def json(self, name: str, value: Any) -> None:
        self.text(name, json.dumps(value, ensure_ascii=False, indent=1))

    def csv(self, name: str, header: list[str], rows: list[list[Any]]) -> None:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(header)
        for row in rows:
            writer.writerow(["; ".join(map(str, v)) if isinstance(v, list) else ("" if v is None else v) for v in row])
        self.text(name, "﻿" + buffer.getvalue())  # BOM: Excel on Windows then reads UTF-8 correctly


def export_knowledge(app, dest: Path | str, *, max_privacy: str = "academic-confidential",
                     formats: tuple[str, ...] = FORMATS, progress: Progress | None = None) -> dict:
    progress = progress or (lambda *_a, **_k: None)
    if max_privacy not in PRIVACY_ORDER:
        raise ValueError(f"Unknown privacy class '{max_privacy}'. Use one of: {', '.join(PRIVACY_ORDER)}.")
    unknown = [f for f in formats if f not in FORMATS]
    if unknown or not formats:
        raise ValueError(f"Unknown export format(s): {', '.join(unknown) or 'none given'}. Use: {', '.join(FORMATS)}.")
    limit = privacy_rank(max_privacy)
    db = app.db
    dest = Path(dest).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)

    progress(0.05, "Selecting notes")
    all_notes = db.query("SELECT * FROM notes ORDER BY path")
    notes = [n for n in all_notes if privacy_rank(n["privacy"]) <= limit]
    included = {n["id"] for n in notes}
    excluded = [n for n in all_notes if n["id"] not in included]
    note_privacy = {n["id"]: n["privacy"] for n in all_notes}

    def ok(note_id: str | None) -> bool:
        return note_id in included

    # Attachments: ingested originals carry their own class; other files follow the notes that link to them.
    attachment_privacy = {}
    for row in db.query("SELECT stored_path, privacy FROM ingested_files WHERE stored_path LIKE 'vault:%'"):
        attachment_privacy[PurePosixPath(row["stored_path"][6:]).name.casefold()] = row["privacy"]
    links = db.query("SELECT src_id, dst_id, dst_name, kind FROM links")
    linked_from: dict[str, set[bool]] = {}
    for row in links:
        if row["dst_id"] is None:
            linked_from.setdefault(_link_name(row["dst_name"]), set()).add(ok(row["src_id"]))

    def name_allowed(name: str) -> bool:
        if name in attachment_privacy:
            return privacy_rank(attachment_privacy[name]) <= limit
        refs = linked_from.get(name)
        return not refs or True in refs  # unreferenced, or used by at least one exported note

    def file_allowed(rel: str) -> bool:
        return name_allowed(PurePosixPath(rel).name.casefold())

    # Links inside exported notes that point at left-out notes or attachments are replaced, so an export never
    # reveals what it leaves out (a link's target is often a title).
    hidden: dict[str, set[str]] = {}
    for row in links:
        if not ok(row["src_id"]):
            continue
        gone = (row["dst_id"] is not None and not ok(row["dst_id"])) or \
            (row["dst_id"] is None and not name_allowed(_link_name(row["dst_name"])))
        if gone:
            target = row["dst_name"].split("|", 1)[0].split("#", 1)[0].strip().casefold()
            hidden.setdefault(row["src_id"], set()).update({target, PurePosixPath(target).name})
    redactions = 0

    def redact(note_id: str, value: Any) -> Any:
        nonlocal redactions
        names = hidden.get(note_id)
        if not names:
            return value
        if isinstance(value, dict):
            return {k: redact(note_id, v) for k, v in value.items()}
        if isinstance(value, list):
            return [redact(note_id, v) for v in value]
        if not isinstance(value, str):
            return value

        def swap(m: re.Match) -> str:
            nonlocal redactions
            target = m.group(2).strip().casefold()
            if target in names or PurePosixPath(target).name in names or f"{target}.md" in names:
                redactions += 1
                return "(excluded attachment)" if m.group(1) else "(excluded note)"
            return m.group(0)

        return WIKILINK.sub(swap, value)

    def scrub(note_id: str | None, text: Any) -> Any:
        """For derived text (summaries, claims, tasks …) where links were flattened to their titles: also replace
        the left-out titles written as plain text."""
        names = hidden.get(note_id or "")
        if not names or not isinstance(text, str):
            return text
        text = redact(note_id, text)
        plain = sorted((n for n in names if len(n) >= 3), key=len, reverse=True)
        return re.sub("|".join(re.escape(n) for n in plain), "(excluded note)", text, flags=re.I) if plain else text

    counts: dict[str, int] = {}
    tmp = dest.with_name(dest.name + ".part")
    root = dest.stem or "synapse-export"
    try:
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            out = _Zip(zf, root)
            by_path = {n["path"]: n for n in all_notes}
            vault_root = app.fs.root
            bodies: dict[str, str] = {}
            skipped_files = 0
            progress(0.15, "Copying Markdown and attachments")
            for dirpath, dirnames, filenames in os.walk(vault_root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                                     and not (Path(dirpath) / d).is_symlink())
                for name in sorted(filenames):
                    full = Path(dirpath) / name
                    if name.startswith(".") or full.is_symlink() or not full.is_file():
                        continue
                    rel = full.relative_to(vault_root).as_posix()
                    note = by_path.get(rel)
                    if note is not None and not ok(note["id"]):
                        skipped_files += 1
                        continue
                    if note is None and not rel.lower().endswith(".md") and not file_allowed(rel):
                        skipped_files += 1
                        continue
                    if note is not None:
                        bodies[note["id"]] = full.read_text(encoding="utf-8", errors="replace")
                    if "markdown" in formats:
                        if note is not None and note["id"] in hidden:
                            zf.writestr(f"{root}/markdown/{rel}", redact(note["id"], bodies[note["id"]]).encode("utf-8"),
                                        compress_type=zipfile.ZIP_DEFLATED)
                        else:
                            zf.write(full, f"{root}/markdown/{rel}", compress_type=zipfile.ZIP_DEFLATED)
                        counts["files"] = counts.get("files", 0) + 1

            progress(0.45, "Writing structured data")
            links_redacted = redactions
            note_records = []
            for n in notes:
                text = bodies.get(n["id"], "")
                body = split_frontmatter(text)[2] if text else ""
                note_records.append({
                    "id": n["id"], "path": n["path"], "title": n["title"], "type": n["type"],
                    "domain": n["domain"], "domains": _loads(n["domains"], []), "tags": _loads(n["tags"], []),
                    "aliases": _loads(n["aliases"], []), "privacy": n["privacy"], "status": n["status"],
                    "evidence": n["evidence"], "importance": n["importance"], "summary": scrub(n["id"], n["summary"]),
                    "projects": _loads(n["projects"], []), "created": n["created"], "updated": n["updated"],
                    "word_count": n["word_count"], "frontmatter": redact(n["id"], _loads(n["frontmatter"], {})),
                    "body": redact(n["id"], body),
                })
            relations = []
            for r in db.query("SELECT * FROM links ORDER BY id"):
                if not ok(r["src_id"]) or (r["dst_id"] is not None and not ok(r["dst_id"])):
                    continue
                # Oriented as the relation reads: a link written "caused_by" in note A to B is "B causes A".
                # "declared_in" is the note whose text contains the relation.
                here = {"id": r["src_id"], "name": None}
                there = {"id": r["dst_id"], "name": r["dst_name"]}
                start, end = (there, here) if r["reversed"] else (here, there)
                relations.append({
                    "source": start["id"], "source_name": start["name"], "target": end["id"], "target_name": end["name"],
                    "relation": r["rel"], "label": relation_info(r["rel"]).label, "kind": r["kind"],
                    "confidence": r["confidence"], "evidence": r["evidence"], "status": r["status"],
                    "sources": _loads(r["sources"], []), "asserted_by": r["by"], "declared_in": r["src_id"],
                })
            claims = [{"id": c["id"], "note_id": c["note_id"], "text": scrub(c["note_id"], c["text"]),
                       "status": c["status"],
                       "evidence": c["evidence"], "confidence": c["confidence"], "sources": _loads(c["sources"], []),
                       "asserted_by": c["by"], "added": c["added"]}
                      for c in db.query("SELECT * FROM claims ORDER BY note_id, line") if ok(c["note_id"])]
            sources = [{key: (_loads(s[key], []) if key == "authors" else s[key]) for key in s.keys()}
                       for s in db.query("SELECT * FROM sources ORDER BY year DESC, title") if ok(s["note_id"])]
            memories = [{**dict(m), "text": scrub(m["note_id"], m["text"])}
                        for m in db.query("SELECT id, kind, note_id, text, created, updated, confidence, importance, "
                                          "privacy FROM memories ORDER BY created")
                        if ok(m["note_id"]) and privacy_rank(m["privacy"]) <= limit]
            questions = [{**dict(q), "text": scrub(q["note_id"], q["text"])}
                         for q in db.query("SELECT id, note_id, text, answered FROM questions") if ok(q["note_id"])]
            tasks = [{**dict(t), "text": scrub(t["note_id"], t["text"])}
                     for t in db.query("SELECT id, note_id, text, done, due FROM tasks") if ok(t["note_id"])]
            conversations = []
            for conv in db.query("SELECT * FROM conversations ORDER BY created"):
                privacy = note_privacy.get(conv["note_id"], app.config.privacy.default_privacy) \
                    if conv["note_id"] else app.config.privacy.default_privacy
                if (conv["note_id"] and conv["note_id"] not in included) or privacy_rank(privacy) > limit:
                    continue
                messages = [{"role": m["role"], "content": m["content"], "created": m["created"],
                             "provider": m["provider"], "model": m["model"]}
                            for m in db.query("SELECT * FROM messages WHERE conversation_id = ? ORDER BY created",
                                              (conv["id"],))]
                conversations.append({"id": conv["id"], "title": conv["title"], "created": conv["created"],
                                      "updated": conv["updated"], "note_id": conv["note_id"], "messages": messages})
            counts.update(notes=len(notes), relations=len(relations), claims=len(claims), sources=len(sources),
                          memories=len(memories), conversations=len(conversations), questions=len(questions),
                          tasks=len(tasks))

            if "json" in formats:
                for name, value in (("notes", note_records), ("relations", relations), ("claims", claims),
                                    ("sources", sources), ("memories", memories), ("questions", questions),
                                    ("tasks", tasks), ("conversations", conversations)):
                    out.json(f"json/{name}.json", value)
            if "csv" in formats:
                out.csv("csv/notes.csv", ["id", "path", "title", "type", "domain", "domains", "tags", "privacy",
                                          "status", "evidence", "importance", "created", "updated", "word_count",
                                          "summary"],
                        [[n[k] for k in ("id", "path", "title", "type", "domain", "domains", "tags", "privacy",
                                         "status", "evidence", "importance", "created", "updated", "word_count",
                                         "summary")] for n in note_records])
                columns = ["source", "source_name", "target", "target_name", "relation", "label", "kind", "confidence",
                           "evidence", "status", "sources", "asserted_by", "declared_in"]
                out.csv("csv/relations.csv", columns, [[r[k] for k in columns] for r in relations])
                out.csv("csv/claims.csv", ["id", "note_id", "text", "status", "evidence", "confidence", "sources",
                                           "asserted_by", "added"],
                        [[c[k] for k in ("id", "note_id", "text", "status", "evidence", "confidence", "sources",
                                         "asserted_by", "added")] for c in claims])
                source_cols = ["id", "note_id", "kind", "title", "authors", "year", "venue", "doi", "pmid", "pmcid",
                               "arxiv", "nct", "url", "study_design", "evidence_level", "peer_reviewed", "retracted",
                               "verified", "retrieved", "provider", "cited_by"]
                out.csv("csv/sources.csv", source_cols, [[s.get(k) for k in source_cols] for s in sources])
            if "graphml" in formats:
                progress(0.8, "Writing the graph")
                out.text("graph/knowledge.graphml", _graphml(note_records, relations))

            manifest = {
                "format": "synapse-export/1", "created": iso(), "synapse_version": __version__,
                "max_privacy": max_privacy, "formats": list(formats), "counts": counts,
                "excluded": {"notes": len(excluded), "files": skipped_files,
                             "links_replaced": links_redacted if "markdown" in formats else redactions,
                             "reason": f"privacy above '{max_privacy}'" if excluded or skipped_files else None},
            }
            out.json("manifest.json", manifest)
            out.text("README.md", _readme(manifest))
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    progress(1.0, "Export complete")
    return {"path": str(dest), "bytes": dest.stat().st_size, **manifest}


def _graphml(notes: list[dict], relations: list[dict]) -> str:
    import networkx as nx

    graph = nx.MultiDiGraph()
    for n in notes:
        attrs = {"label": n["title"], "type": n["type"], "domain": n["domain"] or "", "privacy": n["privacy"],
                 "path": n["path"], "created": n["created"] or "", "updated": n["updated"] or "",
                 "domains": "; ".join(n["domains"]), "tags": "; ".join(n["tags"])}
        if isinstance(n["importance"], (int, float)):
            attrs["importance"] = n["importance"]
        graph.add_node(n["id"], **attrs)
    for r in relations:
        if not r["source"] or not r["target"]:
            continue  # unresolved links have no node to point at
        attrs = {"relation": r["relation"], "kind": r["kind"], "evidence": r["evidence"] or "",
                 "status": r["status"] or "", "asserted_by": r["asserted_by"] or "",
                 "sources": json.dumps(r["sources"], ensure_ascii=False)}
        if isinstance(r["confidence"], (int, float)):
            attrs["confidence"] = float(r["confidence"])
        graph.add_edge(r["source"], r["target"], **attrs)
    return "\n".join(nx.generate_graphml(graph, named_key_ids=True))


def _readme(manifest: dict) -> str:
    c = manifest["counts"]
    excluded = manifest["excluded"]
    lines = [
        "# SYNAPSE knowledge export",
        "",
        f"Created {manifest['created']} by SYNAPSE {manifest['synapse_version']}.",
        "",
        f"Contains {c.get('notes', 0)} notes, {c.get('relations', 0)} relations, {c.get('claims', 0)} claims, "
        f"{c.get('sources', 0)} sources, {c.get('memories', 0)} memories and {c.get('conversations', 0)} "
        "conversations.",
        "",
        f"Privacy filter: notes up to **{manifest['max_privacy']}** are included."
        + (f" {excluded['notes']} note(s) and {excluded['files']} file(s) above that class were left out, with "
           "their claims, sources, memories, conversations and the relations pointing at them."
           if excluded["notes"] or excluded["files"] else ""),
        "",
        (f"{excluded['links_replaced']} link(s) in exported notes pointed at left-out notes or attachments and were "
         "replaced by *(excluded note)* or *(excluded attachment)*. Plain-text mentions are not changed: check notes "
         "you share for names you do not want to reveal." if excluded.get("links_replaced") else
         "No exported note links to a left-out note."),
        "",
        "## Folders",
        "",
        "- `markdown/` - the notes and attachments as in the Obsidian vault (open the folder as a vault).",
        "- `json/` - notes (with frontmatter and body), relations, claims, sources, memories, questions, tasks and",
        "  conversations. Relations carry their type, confidence, evidence status, provenance (`sources`) and who",
        "  asserted them (`asserted_by`: a person, a model, or the vault).",
        "- `csv/` - the same tables for spreadsheets (lists are joined with `; `; UTF-8 with a byte-order mark).",
        "- `graph/knowledge.graphml` - the knowledge graph (open with Gephi, Cytoscape or yEd). Nodes are notes;",
        "  edges are typed relations with their confidence and provenance.",
        "",
        "Relations marked as association are not causal claims. Claims and relations proposed by a model keep the",
        "status they had in SYNAPSE (for example *proposed* or *unverified*); an export does not verify them.",
    ]
    return "\n".join(lines) + "\n"
