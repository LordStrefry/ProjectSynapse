"""Background loops started by the server: maintenance (embeddings, backups, housekeeping, discoveries) and the
research queue's scheduler.

Each loop is defensive: failures are logged and retried later, never crash the server. The maintenance loops
never contact the internet. The research queue does, but only for tasks you submitted or approved (or, if you
chose that autonomy level, follow-up tasks within the limits you set), and only through the logged research
client, within each task's request budget.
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

    def remote():
        # Read-only: `tailscale status` and `tailscale serve status`, so other devices' requests are recognised.
        app.remote.refresh()

    threading.Thread(target=app.remote._safe_refresh, name="synapse-remote-check", daemon=True).start()
    threads.append(_loop("remote", 120.0, stop, remote))
    threads.append(_loop("embeddings", 5.0, stop, embed))
    threads.append(_loop("housekeeping", 3600.0, stop, housekeeping))
    threads.append(_loop("backups", 600.0, stop, backups))
    threads.append(_loop("discoveries", 1800.0, stop, discoveries))
    # Run one embedding pass soon after startup.
    threading.Timer(1.0, lambda: (not stop.is_set()) and _safe(embed)).start()
    try:
        # Document imports are not research: they run even when the research queue is switched off.
        app.nocturne.start(stop, queues=None if app.config.nocturne.enabled else ("ingest",))
        threading.Timer(2.0, lambda: (not stop.is_set()) and _safe(app.library.recover)).start()
    except Exception:  # pragma: no cover - the server runs without the research queue
        log.exception("the research queue could not start")
    return threads


def _safe(func):
    try:
        func()
    except Exception:  # pragma: no cover
        log.exception("startup task failed")
