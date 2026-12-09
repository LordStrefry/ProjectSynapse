"""SYNAPSE - a living, local-first personal knowledge operating system.

The Obsidian vault is the durable source of truth. Everything in the SQLite
database that is derived from the vault can be rebuilt with ``synapse rebuild``.
"""

__version__ = "0.1.0"
SCHEMA_NOTE_VERSION = 1  # value of the ``synapse`` frontmatter key written to managed notes
