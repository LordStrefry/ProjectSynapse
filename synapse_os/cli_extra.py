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


def register(sub) -> None:
    p = sub.add_parser("search", help="hybrid search of the knowledge base (supports type:, domain:, tag: ...)")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("embed", help="compute missing search vectors now (normally done in the background)")
    p.set_defaults(func=cmd_embed)
