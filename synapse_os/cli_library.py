"""Import books from this computer and inspect their indexing progress."""

from __future__ import annotations

import sys
from pathlib import Path

from .cli import _app, _print
from .config import PRIVACY_ORDER
from .library.service import LibraryError
from .proclock import ProcessLock


def _progress(doc: dict) -> str:
    processed = doc["pages_read"]
    searchable = max(0, processed - doc["pages_empty"] - doc["pages_failed"])
    total = str(doc["pages"]) if doc["pages"] else "?"
    unit = "chapters" if doc["kind"] == "epub" else "pages"
    return (f'{doc["id"]}  {doc["title"]} · {doc["state_label"]} · {searchable}/{total} {unit} searchable '
            f'({processed} read, {doc["pages_empty"]} without text, {doc["pages_failed"]} failed)')


def cmd_library(args) -> int:
    app = _app(args)
    try:
        if args.action == "import":
            lock = ProcessLock(app.paths.run_dir / "library-intake.lock")
            if not lock.acquire():
                raise LibraryError("Another library import is being queued. Try again after it finishes.")
            try:
                result = app.library.add_file(Path(args.path).expanduser(),
                                              mode="reference" if args.reference else "copy",
                                              title=args.title, privacy=args.privacy,
                                              index_existing=args.index_existing)
            finally:
                lock.release(remove=False)
            if args.json:
                _print(result, True)
            else:
                print(result["message"])
                if result["doc"]:
                    print(f'Book ID: {result["doc"]["id"]}')
                    print("The SYNAPSE server processes queued imports while it runs.")
                else:
                    print("Add --index-existing to build a separate page index for the earlier import.")
            return int(result["doc"] is None)

        if not (app.paths.library_dir / "library.db").is_file():
            if args.id:
                raise LookupError(args.id)
            docs = []
        elif args.id:
            docs = [app.library.get(args.id)]
        else:
            docs = app.library.list(limit=max(1, min(args.limit, 500)), offset=max(0, args.offset))
        if args.json:
            _print(docs[0] if args.id else docs, True)
        elif docs:
            for doc in docs:
                print(_progress(doc))
                if detail := doc.get("error") or doc.get("message"):
                    print(f"  {detail}")
        else:
            print("No books on this page of the library.")
        return 0
    except LookupError:
        print(f"No imported book with ID {args.id}.", file=sys.stderr)
        return 1
    except (LibraryError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        app.shutdown()


def register(sub) -> None:
    parser = sub.add_parser("library", help="import local books and check page indexing")
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("import", help="queue a PDF or EPUB from this computer")
    add.add_argument("path")
    add.add_argument("--reference", action="store_true", help="read the file in place without copying it")
    add.add_argument("--index-existing", action="store_true",
                     help="index a book previously added through ordinary document import")
    add.add_argument("--title")
    add.add_argument("--privacy", choices=PRIVACY_ORDER)
    add.add_argument("--json", action="store_true")
    add.set_defaults(func=cmd_library)

    status = actions.add_parser("status", help="show searchable pages, failures, and import status")
    status.add_argument("id", nargs="?", help="library book ID (omit to list books)")
    status.add_argument("--limit", type=int, default=100)
    status.add_argument("--offset", type=int, default=0)
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_library)
