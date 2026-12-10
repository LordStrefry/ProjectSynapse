"""Additional CLI commands for subsystems (search, server, ingestion, backups, MCP ...).

Each subsystem adds its commands here once it exists, so ``synapse --help`` only ever lists commands
that actually work.
"""

from __future__ import annotations

import json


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


def register(sub) -> None:
    p = sub.add_parser("ingest", help="add a document, data file, bibliography, chat export or web page")
    p.add_argument("target", nargs="?", help="file path, http(s) address, or an ingest id with --reprocess")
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
    p.add_argument("--list", action="store_true", help="list ingested files")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("search", help="hybrid search of the knowledge base (supports type:, domain:, tag: ...)")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("embed", help="compute missing search vectors now (normally done in the background)")
    p.set_defaults(func=cmd_embed)
