"""Additional CLI commands for subsystems (search, server, ingestion, backups, MCP ...).

Each subsystem adds its commands here once it exists, so ``synapse --help`` only ever lists commands
that actually work.
"""

from __future__ import annotations


def register(sub) -> None:  # noqa: ARG001 - subsystems append to this as they are implemented
    return None
