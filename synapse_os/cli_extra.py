"""Additional CLI commands for subsystems (search, server, ingestion, backups, MCP ...).

Each subsystem adds its commands here once it exists, so ``synapse --help`` only ever lists commands
that actually work.
"""

from __future__ import annotations

import json
from pathlib import Path


def _app(args, refresh: bool = True):
    from .cli import _app as make

    app = make(args)
    if refresh:
        app.refresh_index()
    return app


def cmd_search(args) -> int:
    app = _app(args)
    app.search.ensure_embeddings(limit=5000)
    res = app.search.search(" ".join(args.query), limit=args.limit)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    else:
        print(f"{res['total']} results ({res['elapsed_ms']} ms, semantic model: {res['semantic_model'] or 'none'})")
        for r in res["results"]:
            why = ", ".join(sorted({x["kind"] for x in r["reasons"]}))
            print(f"  {r['score']:.2f}  {r['title']}  [{r['type']}]  ({why})\n        {r['path']}")
    app.shutdown()
    return 0


def cmd_embed(args) -> int:
    app = _app(args)
    total = 0
    while True:
        done = app.search.ensure_embeddings(limit=512)
        total += done
        if done == 0:
            break
    print(f"Embedded {total} passages/claims/memories.")
    print(json.dumps(app.search.status(), indent=2))
    app.shutdown()
    return 0


def cmd_ingest(args) -> int:
    import sys

    from .ingest import IngestError

    app = _app(args)
    try:
        if args.list:
            for row in app.ingest.list(limit=args.limit):
                state = "" if row["note_exists"] else "  (note deleted)"
                print(f"{row['id']}  {str(row['ingested'])[:10]}  {row['mime'] or '?':12} {row['original_name']}"
                      f"  ->  {row['note_path'] or '-'}{state}")
            return 0
        if not args.target:
            print("Give a file path or a web address (or --list).", file=sys.stderr)
            return 2

        def progress(fraction: float, message: str = "") -> None:
            if not args.json:
                print(f"  [{fraction * 100:3.0f}%] {message}", file=sys.stderr)

        options = dict(use_ai=not args.no_ai, lookup_metadata=False if args.no_lookup else (True if args.lookup else None),
                       allow_sensitive=args.allow_sensitive, approve_external_ai=args.approve_external_ai,
                       progress=progress, actor="cli")
        target = Path(args.target).expanduser() if not args.target.startswith(("http://", "https://")) else None
        if not args.reprocess and target is not None and (target.is_dir() or target.suffix.lower() == ".zip"):
            return _ingest_many(app, args, target, progress)
        try:
            if args.reprocess:
                result = app.ingest.reprocess(args.target, **options)
            elif args.target.startswith(("http://", "https://")):
                result = app.ingest.ingest_url(args.target, privacy=args.privacy, project=args.project,
                                               title=args.title, replace_existing=args.replace, **options)
            else:
                result = app.ingest.ingest_path(args.target, privacy=args.privacy, project=args.project,
                                                title=args.title, replace_existing=args.replace, **options)
        except (IngestError, LookupError) as exc:
            print(f"Not ingested: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False, default=str))
        else:
            print(result.message)
            if result.note:
                print(f"  note:    {result.note['path']}")
            if result.file:
                print(f"  file:    {result.file}")
            if result.privacy:
                print(f"  privacy: {result.privacy}")
            for warning in result.warnings:
                print(f"  ! {warning}")
            if result.ai and result.ai.get("label"):
                print(f"  AI:      {result.ai['label']}")
        return 0 if result.status != "blocked" else 3
    finally:
        app.shutdown()


def _size(n: int | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def cmd_backup(args) -> int:
    import sys

    from .backup import BackupError

    app = _app(args, refresh=args.action in ("create", "restore"))
    progress = (lambda f, m="": print(f"  [{f * 100:3.0f}%] {m}", file=sys.stderr)) if not args.json else None
    try:
        action = args.action
        if action in ("list", "status"):
            data = app.backups.status() if action == "status" else app.backups.list()
            if args.json:
                print(json.dumps(data, indent=2, default=str))
            elif action == "status":
                latest = data["latest"]
                print(f"Backups: {'on' if data['enabled'] else 'OFF'}, every {app.config.backup.interval_hours:g} h, "
                      f"stored in {data['directory']} ({_size(data['stored_bytes'])})")
                print(f"Snapshots: {data['snapshots']}; latest: {latest['id'] + ' (' + latest['reason'] + ')' if latest else 'none'}")
                if data["next_due"]:
                    print(f"Next scheduled backup: {data['next_due']}")
                if data["inside_vault"]:
                    print("Warning: the backup folder is inside the vault; it is excluded from backups.")
                if data["last_error"]:
                    print(f"Last error: {data['last_error']}")
                print(data["note"])
            else:
                for snap in data:
                    stats = snap.get("stats") or {}
                    flag = " [keep]" if snap.get("keep") else ""
                    print(f"{snap['id']}  {snap['reason']:<14} {stats.get('files', 0):>6} files "
                          f"{_size(stats.get('bytes')):>9}  +{_size(stats.get('stored_bytes')):>9}{flag}"
                          f"{'  ' + snap['label'] if snap.get('label') else ''}")
                if not data:
                    print("No backups yet. Create one with: synapse backup create")
            return 0
        if action == "create":
            result = app.backups.create("manual", label=args.label, keep=args.keep, progress=progress)
            stats = result["stats"]
            print(f"Backup {result['id']}: {stats['files']} files ({_size(stats['bytes'])}) plus settings and "
                  f"records. {stats['new_objects']} new or changed item(s) stored ({_size(stats['stored_bytes'])}) "
                  f"in {stats['seconds']} s.")
            if result["skipped"]:
                print(f"Skipped (could not be read): {', '.join(result['skipped'][:10])}")
            return 0
        if not args.target:
            print("Give a snapshot id (see: synapse backup list) or a file.", file=sys.stderr)
            return 2
        if action == "verify":
            report = app.backups.verify(args.target, deep=args.deep)
            print(json.dumps(report, indent=2) if args.json else
                  ("OK: every file of the snapshot is present" + (" and intact." if args.deep else ".")) if report["ok"]
                  else f"PROBLEM: {len(report['missing'])} missing, {len(report['damaged'])} damaged.")
            return 0 if report["ok"] else 1
        if action == "restore":
            from .cli_server import _port_in_use

            if _port_in_use(app.config.server.host, app.config.server.port) and not args.force:
                print("The SYNAPSE server seems to be running. Stop it first (or restore from the web interface), "
                      "so that nothing writes to the vault during the restore.", file=sys.stderr)
                return 1
            snap = next((s for s in app.backups.list() if s["id"] == args.target), None)
            if snap is None:
                print(f"No backup snapshot '{args.target}'.", file=sys.stderr)
                return 1
            if not args.yes:
                print(f"Restore snapshot {snap['id']} from {snap['created']}? Your vault, settings and records will be "
                      "made to match it. Current files that differ are moved to SYNAPSE's trash and a safety snapshot "
                      "is taken first, so this can be undone.")
                if input("Type RESTORE to continue: ").strip() != "RESTORE":
                    print("Cancelled; nothing was changed.")
                    return 1
            result = app.backups.restore(args.target, actor="cli", progress=progress)
            files = result["files"]
            print(f"Restored {args.target}: {files['written']} file(s) written, {files['unchanged']} unchanged, "
                  f"{files['replaced'] + files['moved_to_trash']} moved to SYNAPSE's trash.")
            for setting in (result["config"].get("kept_current") or []):
                print(f"Kept your current setting {setting['setting']}: {setting['reason']}")
            for note in result["notes"]:
                print(note)
            return 0
        if action == "archive":
            dest = args.output or f"synapse-backup-{args.target}.zip"
            info = app.backups.archive(args.target, dest, progress=progress)
            print(f"Wrote {info['path']} ({_size(info['bytes'])}). {info['warning']}")
            return 0
        if action == "import":
            info = app.backups.import_archive(args.target, progress=progress)
            print(f"Imported snapshot {info['id']}" + (" (it was already here)" if info["already_present"] else "")
                  + f". Restore it with: synapse backup restore {info['id']}")
            return 0
        if action == "delete":
            info = app.backups.delete(args.target)
            print(f"Deleted {info['deleted']}; freed {_size(info['bytes_freed'])}.")
            return 0
        if action == "prune":
            info = app.backups.prune()
            print(f"Removed {len(info['removed'])} snapshot(s); kept {info['kept']}; freed {_size(info['bytes_freed'])}.")
            return 0
        return 2
    except LookupError as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 1
    except BackupError as exc:
        print(f"Backup error: {exc}", file=sys.stderr)
        return 1
    finally:
        app.shutdown()


def cmd_export(args) -> int:
    import sys

    from .export import FORMATS, export_knowledge

    app = _app(args)
    try:
        result = export_knowledge(app, args.output, max_privacy=args.max_privacy,
                                  formats=tuple(args.format or FORMATS),
                                  progress=None if args.json else (lambda f, m="": print(f"  [{f * 100:3.0f}%] {m}",
                                                                                         file=sys.stderr)))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        app.shutdown()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        c, x = result["counts"], result["excluded"]
        print(f"Exported {c['notes']} notes, {c['relations']} relations, {c['sources']} sources and "
              f"{c['conversations']} conversations to {result['path']} ({_size(result['bytes'])}).")
        if x["notes"] or x["files"]:
            print(f"Left out (privacy above {result['max_privacy']}): {x['notes']} note(s), {x['files']} file(s); "
                  f"{x['links_replaced']} link(s) to them replaced.")
    return 0


def cmd_voice(args) -> int:
    import sys

    from .voice import VoiceUnavailable

    app = _app(args, refresh=False)
    try:
        if args.action == "status":
            status = app.voice.status()
            if args.json:
                print(json.dumps(status, indent=2))
            else:
                print(f"Voice: {'on' if status['enabled'] else 'off'} ({status['listening']}).")
                print(f"Speech recognition: {status['stt']['message']}")
                print(f"Spoken answers: {status['tts']['message']}")
            return 0
        if args.action == "setup":
            print(f"Loading the Whisper '{app.config.voice.whisper_model}' model (downloaded once from Hugging Face "
                  "if it is not on this computer yet) ...", file=sys.stderr)
            result = app.voice.setup()
            print(f"Whisper model '{result['model']}' is ready ({result['seconds']} s). Speech is transcribed on "
                  "this computer.")
            return 0
        if args.action == "recordings":
            items = app.voice.recordings()
            if not items:
                print("No recordings are kept." + ("" if app.config.privacy.keep_audio else
                                                    " (Recordings are deleted after transcription.)"))
            for item in items:
                print(f"{item['name']}  {_size(item['bytes'])}  {(item['transcript'] or '')[:80]}")
            return 0
        if args.action == "delete":
            if not args.name:
                print("Name the recording to delete (see: synapse voice recordings).", file=sys.stderr)
                return 2
            if not app.voice.delete_recording(args.name):
                print(f"No recording named {args.name}.", file=sys.stderr)
                return 1
            print(f"Deleted {args.name}.")
            return 0
    except VoiceUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        app.shutdown()
    return 2


def _ingest_many(app, args, target: Path, progress) -> int:
    """A folder or a ZIP archive: a quick first pass now, the slower analysis queued in the research queue."""
    import sys

    from .ingest import IngestError

    options = dict(privacy=args.privacy, project=args.project, actor="cli", allow_sensitive=args.allow_sensitive,
                   analyze=False if args.no_analysis else None, when="now" if args.analyze_now else "tonight",
                   progress=progress)
    try:
        if target.is_dir():
            out = app.ingest.bulk.ingest_folder(target, recursive=not args.no_recurse, **options)
        else:
            if not target.is_file():
                print(f"Not ingested: no such file: {target}", file=sys.stderr)
                return 1
            out = app.ingest.bulk.ingest_archive(target.read_bytes(), target.name, **options)
    except IngestError as exc:
        print(f"Not ingested: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
        return 0
    print(out["message"])
    for item in out["items"]:
        if item["status"] in ("created", "updated"):
            print(f"  + {item['name']}  ->  {item['note_title'] or item['note_id']}")
        elif item["status"] != "duplicate" or args.verbose:
            print(f"  {'!' if item['status'] in ('failed', 'blocked') else '-'} {item['name']}: {item['message']}")
    if out["task"]:
        print(f"Research queue: {out['task']['title']} ({out['task']['state_label']}, task {out['task']['id']})")
    return 0


def register(sub) -> None:
    p = sub.add_parser("ingest", help="add a document, folder, ZIP archive, bibliography, chat export or web page")
    p.add_argument("target", nargs="?", help="file, folder or ZIP path, http(s) address, or an ingest id with "
                                             "--reprocess")
    p.add_argument("--privacy", choices=["public", "personal", "private", "academic-confidential", "restricted"])
    p.add_argument("--project", help="project note id or title to associate")
    p.add_argument("--title")
    p.add_argument("--no-ai", action="store_true", help="do not ask any language model")
    p.add_argument("--lookup", action="store_true", help="check DOIs online (also for every bibliography entry)")
    p.add_argument("--no-lookup", action="store_true", help="never contact Crossref for this file")
    p.add_argument("--allow-sensitive", action="store_true",
                   help="ingest even if identifiers are detected (the file becomes Restricted and is redacted)")
    p.add_argument("--approve-external-ai", action="store_true",
                   help="allow an external model (e.g. Claude) to read this private document")
    p.add_argument("--replace", action="store_true",
                   help="if this work (same DOI/PMID) already has a document, attach this copy to its note instead")
    p.add_argument("--reprocess", action="store_true", help="re-run extraction for an ingest id")
    p.add_argument("--no-recurse", action="store_true", help="folders: only the files directly in the folder")
    p.add_argument("--no-analysis", action="store_true",
                   help="folders and archives: do not queue the slower analysis of the new documents")
    p.add_argument("--analyze-now", action="store_true",
                   help="folders and archives: run the slower analysis as soon as the queue allows (default: tonight)")
    p.add_argument("--verbose", "-v", action="store_true", help="folders and archives: also list duplicates")
    p.add_argument("--list", action="store_true", help="list ingested files")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("backup", help="create, list, verify, restore, archive or import backups")
    p.add_argument("action", choices=["status", "list", "create", "verify", "restore", "archive", "import", "delete",
                                      "prune"])
    p.add_argument("target", nargs="?", help="snapshot id (verify/restore/archive/delete) or archive file (import)")
    p.add_argument("--label", help="a note to remember this backup by (create)")
    p.add_argument("--keep", action="store_true", help="never prune this snapshot (create)")
    p.add_argument("--deep", action="store_true", help="re-read and checksum every file (verify)")
    p.add_argument("--output", help="where to write the archive (archive)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation (restore)")
    p.add_argument("--force", action="store_true", help="restore even if a server seems to be running")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("export", help="export knowledge as Markdown, JSON, CSV and GraphML (one ZIP file)")
    p.add_argument("output", help="the ZIP file to write")
    p.add_argument("--max-privacy", default="academic-confidential",
                   choices=["public", "personal", "private", "academic-confidential", "restricted"],
                   help="most private class to include (default: everything except Restricted)")
    p.add_argument("--format", action="append", choices=["markdown", "json", "csv", "graphml"],
                   help="limit to these formats (repeatable; default: all)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("voice", help="voice status, download the local speech model, or manage kept recordings")
    p.add_argument("action", choices=["status", "setup", "recordings", "delete"])
    p.add_argument("name", nargs="?", help="recording name (for delete)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("search", help="hybrid search of the knowledge base (supports type:, domain:, tag: ...)")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("embed", help="compute missing search vectors now (normally done in the background)")
    p.set_defaults(func=cmd_embed)
