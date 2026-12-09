"""Secret storage for API keys and tokens.

Secrets never live in the vault, the config file or the source tree. Lookup order:

1. environment variable ``SYNAPSE_SECRET_<NAME>`` (useful for portable installs),
2. the operating-system keyring (Windows Credential Manager, macOS Keychain, Secret Service),
3. ``<SYNAPSE_HOME>/secrets.json``, created with owner-only permissions, as a fallback for systems
   without a keyring. This fallback is plain text protected only by file permissions; the CLI says so.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from .paths import AppPaths

SERVICE = "SYNAPSE"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,63}$")


class SecretNameError(ValueError):
    pass


def _check(name: str) -> str:
    if not name or not _NAME_RE.match(name):
        raise SecretNameError("secret names use lowercase letters, digits, '.', '_' or '-' (max 64)")
    return name


class SecretStore:
    def __init__(self, paths: AppPaths):
        self.file: Path = paths.secrets_file
        self.index_file: Path = paths.home / "secret-names.json"

    # ------------------------------------------------------------------ backends
    @staticmethod
    def _keyring():
        try:
            import keyring
            from keyring.backends import fail

            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring) or "fail" in type(backend).__module__ or \
                    "null" in type(backend).__module__:
                return None
            return keyring
        except Exception:  # noqa: BLE001 - keyring missing or misconfigured
            return None

    def _read_file(self) -> dict:
        if not self.file.exists():
            return {}
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_file(self, data: dict) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, self.file)
        try:
            os.chmod(self.file, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:  # pragma: no cover - Windows ACLs already restrict per-user app data
            pass

    def _names_index(self) -> list[str]:
        try:
            return json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []

    def _save_index(self, names: list[str]) -> None:
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        self.index_file.write_text(json.dumps(sorted(set(names))), encoding="utf-8")

    # ------------------------------------------------------------------ API
    def get(self, name: str) -> str | None:
        if not name:
            return None
        _check(name)
        env = os.environ.get("SYNAPSE_SECRET_" + re.sub(r"[^A-Z0-9]", "_", name.upper()))
        if env:
            return env
        kr = self._keyring()
        if kr is not None:
            try:
                value = kr.get_password(SERVICE, name)
                if value:
                    return value
            except Exception:  # noqa: BLE001
                pass
        return self._read_file().get(name) or None

    def has(self, name: str) -> bool:
        try:
            return bool(self.get(name))
        except SecretNameError:
            return False

    def set(self, name: str, value: str) -> str:
        _check(name)
        kr = self._keyring()
        backend = "file"
        if kr is not None:
            try:
                kr.set_password(SERVICE, name, value)
                backend = "keyring"
                data = self._read_file()
                if name in data:  # never keep a stale plaintext copy
                    data.pop(name)
                    self._write_file(data)
            except Exception:  # noqa: BLE001
                backend = "file"
        if backend == "file":
            data = self._read_file()
            data[name] = value
            self._write_file(data)
        self._save_index(self._names_index() + [name])
        return "the operating-system keyring" if backend == "keyring" else (
            f"{self.file} (owner-only file; no OS keyring was available)")

    def delete(self, name: str) -> None:
        _check(name)
        kr = self._keyring()
        if kr is not None:
            try:
                kr.delete_password(SERVICE, name)
            except Exception:  # noqa: BLE001
                pass
        data = self._read_file()
        if name in data:
            data.pop(name)
            self._write_file(data)
        self._save_index([n for n in self._names_index() if n != name])

    def names(self) -> list[str]:
        return sorted(n for n in self._names_index() if self.has(n))
