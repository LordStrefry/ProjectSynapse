"""API route modules. Every route declares the device permission (scope) it needs."""

from . import ask, auth, ingest, memory, notes, system

ROUTERS = [auth.router, system.router, ask.router, notes.router, memory.router, ingest.router]
