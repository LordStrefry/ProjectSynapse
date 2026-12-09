"""Watch the vault for edits made in Obsidian (or by sync clients) and re-index them.

Uses watchdog (ReadDirectoryChangesW on Windows, FSEvents on macOS, inotify on Linux) with a short
debounce, and always runs a periodic reconciliation scan as a safety net: sync tools sometimes
replace files in ways that do not produce reliable events. If watchdog cannot start, polling alone
keeps SYNAPSE consistent.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from .fs import TMP_MARKER, VaultFS
from .indexer import Indexer

log = logging.getLogger(__name__)


class VaultWatcher:
    def __init__(self, fs: VaultFS, indexer: Indexer, *, debounce: float = 0.8, poll_interval: float = 4.0,
                 reconcile_interval: float = 60.0):
        self.fs = fs
        self.indexer = indexer
        self.debounce = debounce
        self.poll_interval = poll_interval
        self.reconcile_interval = reconcile_interval
        self._pending: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._observer = None
        self._thread: threading.Thread | None = None
        self.mode = "stopped"
        self.events_processed = 0
        self.last_scan: float | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer

            watcher = self

            class _Handler(FileSystemEventHandler):
                def on_any_event(self, event):  # noqa: D401 - watchdog callback
                    if event.is_directory and event.event_type not in ("moved", "deleted"):
                        return
                    for attr in ("src_path", "dest_path"):
                        path = getattr(event, attr, None)
                        if path:
                            watcher._queue(path)

            self._observer = Observer()
            self._observer.schedule(_Handler(), str(self.fs.root), recursive=True)
            self._observer.daemon = True
            self._observer.start()
            self.mode = "events+reconcile"
        except Exception as exc:  # pragma: no cover - platform specific
            log.warning("File events unavailable (%s); falling back to polling", exc)
            self._observer = None
            self.mode = "polling"
        self._thread = threading.Thread(target=self._loop, name="synapse-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=3)
            except Exception:  # pragma: no cover
                pass
        if self._thread:
            self._thread.join(timeout=3)
        self.mode = "stopped"

    # ------------------------------------------------------------------ internals
    def _queue(self, abs_path: str) -> None:
        name = Path(abs_path).name
        if TMP_MARKER in name or not name.lower().endswith(".md"):
            if not Path(abs_path).suffix:  # a directory moved/deleted -> reconcile soon
                with self._lock:
                    self._pending["__scan__"] = time.time()
            return
        try:
            rel = self.fs.rel(abs_path)
        except ValueError:
            return
        if self.fs.is_ignored(rel):
            return
        with self._lock:
            self._pending[rel] = time.time()

    def _loop(self) -> None:
        last_reconcile = time.time()
        interval = self.reconcile_interval if self._observer is not None else self.poll_interval
        while not self._stop.wait(0.25):
            now = time.time()
            ready: list[str] = []
            with self._lock:
                for rel, stamp in list(self._pending.items()):
                    if now - stamp >= self.debounce:
                        ready.append(rel)
                        del self._pending[rel]
            scan_requested = "__scan__" in ready
            for rel in ready:
                if rel == "__scan__":
                    continue
                try:
                    self.indexer.index_path(rel)
                    self.events_processed += 1
                except Exception:
                    log.exception("Failed to re-index %s", rel)
            if scan_requested or now - last_reconcile >= interval:
                try:
                    self.indexer.full_scan()
                    self.last_scan = time.time()
                except Exception:
                    log.exception("Reconciliation scan failed")
                last_reconcile = now

    def status(self) -> dict:
        return {"mode": self.mode, "pending": len(self._pending), "events_processed": self.events_processed,
                "last_scan": self.last_scan}
