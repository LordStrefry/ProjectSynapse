"""The SYNAPSE service container.

One :class:`Synapse` instance wires every subsystem together. The web server, the CLI and the MCP
server all create (or share) one of these. Services are constructed lazily so that, for example,
the MCP server never starts a file watcher and tests only pay for what they use.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from functools import cached_property
from pathlib import Path

from .config import SynapseConfig, load_config, save_config
from .db import Database
from .events import EventBus
from .knowledge.review import ReviewQueue
from .paths import AppPaths
from .vault.bootstrap import bootstrap_vault
from .vault.fs import VaultFS
from .vault.indexer import Indexer
from .vault.notes import NoteService

log = logging.getLogger("synapse")


class Synapse:
    def __init__(self, home: Path | str | None = None, config: SynapseConfig | None = None):
        self.paths = AppPaths(Path(home) if home else None).ensure()
        self.config = config or load_config(self.paths)
        self.db = Database(self.paths.db_file)
        self.db.migrate()
        self.events = EventBus()
        self._watcher = None
        self._workers: list[threading.Thread] = []
        self._stop = threading.Event()

    # ------------------------------------------------------------------ core services
    @cached_property
    def fs(self) -> VaultFS:
        vc = self.config.vault
        return VaultFS(self.config.vault_path, self.paths.history_dir, self.paths.trash_dir,
                       history_versions=vc.history_versions, ignore=vc.ignore)

    @cached_property
    def review(self) -> ReviewQueue:
        return ReviewQueue(self.db, self.events)

    @cached_property
    def indexer(self) -> Indexer:
        return Indexer(self.db, self.fs, self.events, review_hook=self.review.add_from_hook)

    @cached_property
    def notes(self) -> NoteService:
        return NoteService(self.fs, self.db, self.indexer, assign_ids=self.config.vault.assign_ids,
                           default_privacy=self.config.privacy.default_privacy)

    @cached_property
    def secrets(self):
        from .secrets import SecretStore

        return SecretStore(self.paths)

    @cached_property
    def sentinel(self):
        from .sentinel import Sentinel

        return Sentinel(self.db, self.config)

    @cached_property
    def ai(self):
        from .ai import AIRouter

        return AIRouter(self.config, self.sentinel, self.secrets.get)

    @cached_property
    def research(self):
        from .research import ResearchEngine

        return ResearchEngine(self)

    @cached_property
    def claims(self):
        from .cortex.service import ClaimService

        return ClaimService(self)

    @cached_property
    def genesis(self):
        from .genesis import Genesis

        return Genesis(self)

    @cached_property
    def cortex(self):
        from .cortex.workflow import CortexService

        return CortexService(self)

    @cached_property
    def memory(self):
        from .knowledge.memory import MemoryService

        return MemoryService(self)

    @cached_property
    def assistant(self):
        from .assistant import Assistant

        return Assistant(self)

    @cached_property
    def search(self):
        from .search import SearchService

        service = SearchService(self.db, self.config)
        # Imported books are searched too, once any has been imported (a search never creates the library).
        service.library = lambda: self.library if (self.paths.library_dir / "library.db").exists() else None
        return service

    @cached_property
    def ingest(self):
        from .ingest import IngestService

        return IngestService(self)

    @cached_property
    def library(self):
        """Large documents (textbooks), imported in the background and searchable by page."""
        from .library.service import LibraryService

        return LibraryService(self)

    @cached_property
    def backups(self):
        from .backup import BackupService

        return BackupService(self)

    @cached_property
    def graph(self):
        from .knowledge.graph import GraphService

        return GraphService(self)

    @cached_property
    def discovery(self):
        from .knowledge.discovery import DiscoveryService

        return DiscoveryService(self)

    @cached_property
    def learning(self):
        from .knowledge.learning import LearningService

        return LearningService(self)

    @cached_property
    def curation(self):
        from .knowledge.curation import CurationService

        return CurationService(self)

    @cached_property
    def projects(self):
        from .knowledge.projects import ProjectService

        return ProjectService(self)

    @cached_property
    def analysis(self):
        from .analysis.service import AnalysisService

        return AnalysisService(self)

    @cached_property
    def voice(self):
        from .voice import VoiceService

        return VoiceService(self)

    @cached_property
    def offline(self):
        from .offline import OfflineQueue

        return OfflineQueue(self)

    @cached_property
    def jobs(self):
        from .jobs import JobManager

        return JobManager(self)

    @cached_property
    def remote(self):
        """Tailscale's state for access from your other devices (read in the background, never per request)."""
        from .remote import RemoteMonitor

        return RemoteMonitor(lambda: self.config.server.port)

    @cached_property
    def nocturne(self):
        from .nocturne import Nocturne

        return Nocturne(self)

    # ------------------------------------------------------------------ lifecycle
    def save_config(self) -> None:
        save_config(self.paths, self.config)

    def apply_config(self, config: SynapseConfig, *, persist: bool = True) -> None:
        """Switch to a new configuration and propagate it to running services."""
        self.config = config
        if persist:
            self.save_config()
        if "sentinel" in self.__dict__:
            self.sentinel.config = config
        if "ai" in self.__dict__:
            self.ai.reload(config)
        if "search" in self.__dict__:
            self.search.reload_config(config)
        if "research" in self.__dict__:
            self.research.reload_config(config)

    def init_vault(self) -> list[str]:
        created = bootstrap_vault(self.config.vault_path)
        return created

    def startup(self, *, watch: bool | None = None, background: bool = True) -> dict:
        """Prepare the vault and indexes. Safe to call repeatedly."""
        created = self.init_vault()
        removed_tmp = self.fs.cleanup_temp_files()
        report = self.refresh_index()
        if watch if watch is not None else self.config.vault.watch:
            self.start_watcher()
        if background:
            self.start_background_workers()
        return {"created": created, "temp_files_removed": removed_tmp, "scan": report.as_dict()}

    def refresh_index(self):
        """Bring derived tables up to date with the vault (incremental; full rebuild after format changes)."""
        from .vault.indexer import DERIVED_VERSION

        if not self.config.vault_path.exists():
            from .vault.indexer import ScanReport

            return ScanReport()
        if self.db.get_meta("derived_version") != str(DERIVED_VERSION):
            report = self.indexer.rebuild()
            self.db.set_meta("derived_version", str(DERIVED_VERSION))
            return report
        return self.indexer.full_scan()

    def start_watcher(self) -> None:
        if self._watcher is not None:
            return
        from .vault.watcher import VaultWatcher

        self._watcher = VaultWatcher(self.fs, self.indexer, poll_interval=self.config.vault.poll_interval_seconds)
        self._watcher.start()

    @contextlib.contextmanager
    def paused_watcher(self):
        """Stop the vault watcher for a bulk operation (restore) and start it again afterwards."""
        running = self._watcher is not None
        if running:
            self._watcher.stop()
            self._watcher = None
        try:
            yield
        finally:
            if running:
                self.start_watcher()

    def start_background_workers(self) -> None:
        from .workers import start_workers

        self._workers = start_workers(self, self._stop)

    def shutdown(self) -> None:
        self._stop.set()
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None
        for worker in self._workers:
            worker.join(timeout=3)
        if "nocturne" in self.__dict__:
            self.nocturne.stop()
        if "jobs" in self.__dict__:
            self.jobs.shutdown()
        if "library" in self.__dict__:
            self.library.close()
        self.db.close()
