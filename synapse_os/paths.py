"""Locations of SYNAPSE's application data (outside the vault).

Application data (database, history, backups, secrets) lives in a per-user
directory, never inside the vault and never inside the source repository:

* Windows: ``%LOCALAPPDATA%\\SYNAPSE``
* macOS:   ``~/Library/Application Support/SYNAPSE``
* Linux:   ``$XDG_DATA_HOME/synapse`` (default ``~/.local/share/synapse``)

``SYNAPSE_HOME`` overrides the location (used by tests and portable installs).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def default_home() -> Path:
    override = os.environ.get("SYNAPSE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "SYNAPSE"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SYNAPSE"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "synapse"


def default_vault_path() -> Path:
    override = os.environ.get("SYNAPSE_VAULT")
    if override:
        return Path(override).expanduser().resolve()
    # Deliberately not inside "Documents": on Windows that folder is often redirected to
    # OneDrive, which would silently add a second sync service to the vault.
    return Path.home() / "SYNAPSE Vault"


class AppPaths:
    """Resolved directories for one SYNAPSE installation."""

    def __init__(self, home: Path | None = None):
        self.home = Path(home) if home else default_home()

    @property
    def config_file(self) -> Path:
        return self.home / "config.json"

    @property
    def db_file(self) -> Path:
        return self.home / "synapse.db"

    @property
    def secrets_file(self) -> Path:
        return self.home / "secrets.json"

    @property
    def history_dir(self) -> Path:
        return self.home / "history"

    @property
    def trash_dir(self) -> Path:
        return self.home / "trash"

    @property
    def backups_dir(self) -> Path:
        return self.home / "backups"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def uploads_dir(self) -> Path:
        return self.home / "uploads"

    @property
    def originals_dir(self) -> Path:
        """Original ingested files when ``attachments_in_vault`` is disabled."""
        return self.home / "originals"

    @property
    def library_dir(self) -> Path:
        """The document library: its page index (library.db) and the copies of imported textbooks."""
        return self.home / "library"

    @property
    def library_originals_dir(self) -> Path:
        return self.library_dir / "originals"

    @property
    def library_spool_dir(self) -> Path:
        """Chunked uploads in progress. Each upload is one file here until it is complete and verified."""
        return self.library_dir / "spool"

    @property
    def audio_dir(self) -> Path:
        return self.home / "audio"

    @property
    def models_dir(self) -> Path:
        """Downloaded local models (for example the Whisper speech model)."""
        return self.home / "models"

    @property
    def run_dir(self) -> Path:
        """Lock files of running SYNAPSE processes (see proclock.py)."""
        return self.home / "run"

    @property
    def exports_dir(self) -> Path:
        """Exports and backup archives prepared for download (removed after a day)."""
        return self.home / "exports"

    def ensure(self) -> "AppPaths":
        for path in (
            self.home, self.history_dir, self.trash_dir, self.backups_dir, self.cache_dir,
            self.logs_dir, self.uploads_dir, self.originals_dir, self.library_dir, self.library_originals_dir,
            self.library_spool_dir, self.audio_dir, self.exports_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
        return self
