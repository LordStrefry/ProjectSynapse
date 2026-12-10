"""Background maintenance loops started by the server (embeddings, backups, housekeeping, discoveries).

Each loop is defensive: failures are logged and retried later, never crash the server.
None of these loops contacts the internet.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .app import Synapse

log = logging.getLogger(__name__)


def _loop(name: str, interval: float, stop: threading.Event, func) -> threading.Thread:
    def runner():
        while not stop.wait(interval):
            try:
                func()
            except Exception:
                log.exception("background task %s failed", name)

    thread = threading.Thread(target=runner, name=f"synapse-{name}", daemon=True)
    thread.start()
    return thread


def start_workers(app: "Synapse", stop: threading.Event) -> list[threading.Thread]:
    threads = []

    def embed():
        search = getattr(app, "search", None)
        if search is not None:
            search.ensure_embeddings(limit=256)

    def housekeeping():
        app.fs.prune_history_older_than(app.config.vault.history_days)
        app.fs.purge_trash_older_than(app.config.vault.trash_days)
        app.fs.cleanup_temp_files()

    def backups():
        if app.config.backup.enabled and hasattr(app, "backups"):
            app.backups.maybe_scheduled_backup()

    def discoveries():
        # Local analysis of the knowledge base only; approving a suggestion is what starts any research.
        epoch = app.db.get_meta("index_epoch") or "0"
        if app.db.get_meta("discovery_epoch") != epoch:
            app.discovery.refresh()
            app.curation.find_duplicates(flag=True)
            app.db.set_meta("discovery_epoch", epoch)

    threads.append(_loop("embeddings", 5.0, stop, embed))
    threads.append(_loop("housekeeping", 3600.0, stop, housekeeping))
    threads.append(_loop("backups", 600.0, stop, backups))
    threads.append(_loop("discoveries", 1800.0, stop, discoveries))
    # Run one embedding pass soon after startup.
    threading.Timer(1.0, lambda: (not stop.is_set()) and _safe(embed)).start()
    return threads


def _safe(func):
    try:
        func()
    except Exception:  # pragma: no cover
        log.exception("startup task failed")
