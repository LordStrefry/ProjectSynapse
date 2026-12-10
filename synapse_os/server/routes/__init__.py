"""API route modules. Every route declares the device permission (scope) it needs."""

from . import (analysis, ask, auth, backups, cortex, curation, genesis, graph, ingest, learning, library, memory, notes,
               offline, projects, system, tasks, voice)

ROUTERS = [auth.router, system.router, ask.router, notes.router, memory.router, ingest.router, backups.router,
           voice.router, offline.router, graph.router, curation.router, learning.router, projects.router,
           analysis.router, cortex.router, tasks.router, genesis.router, library.router]
