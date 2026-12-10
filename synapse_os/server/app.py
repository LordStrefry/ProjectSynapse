"""The SYNAPSE web server: JSON API + the command-center interface (a PWA) from one local process."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..assistant.conversations import ConversationNotFound
from ..ingest import IngestError
from ..vault.fs import ConflictError, VaultPathError
from ..vault.notes import NoteNotFound
from .auth import DeviceAuth
from .security import SecurityMiddleware

log = logging.getLogger("synapse.server")
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
NO_CACHE = {"Cache-Control": "no-cache"}
LONG_CACHE = {"Cache-Control": "public, max-age=31536000, immutable"}

FALLBACK_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>SYNAPSE</title><body style="font-family:system-ui;background:#070b14;color:#d8e6f3;padding:2rem;max-width:42rem">
<h1 style="color:#4fd1e8">SYNAPSE is running</h1>
<p>The API is available, but the command-center interface has not been built in this installation.</p>
<p>Build it with <code>npm ci &amp;&amp; npm run build</code> in the <code>web/</code> folder (see README), then restart
<code>synapse start</code>.</p></body></html>"""


def _error_body(detail) -> dict:
    if isinstance(detail, dict):
        body = dict(detail)
        body.setdefault("error", body.get("message") or "Request failed")
        return body
    return {"error": str(detail)}


def create_app(core, *, static_dir: Path | None = None) -> FastAPI:
    api = FastAPI(title="SYNAPSE", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    api.state.core = core
    api.state.auth = DeviceAuth(core)

    @api.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        return JSONResponse(_error_body(exc.detail), status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @api.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        problems = []
        for err in exc.errors()[:6]:
            where = ".".join(str(p) for p in err.get("loc", []) if p != "body")
            problems.append(f"{where}: {err.get('msg')}" if where else str(err.get("msg")))
        return JSONResponse({"error": "Invalid request: " + "; ".join(problems)}, status_code=422)

    @api.exception_handler(ConflictError)
    async def conflict(_request: Request, exc: ConflictError):
        return JSONResponse({"error": "The file changed while SYNAPSE was writing it; nothing was overwritten. "
                                      "Reload and try again."}, status_code=409)

    @api.exception_handler(IngestError)
    async def ingest_error(_request: Request, exc: IngestError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @api.exception_handler(VaultPathError)
    async def bad_path(_request: Request, exc: VaultPathError):
        return JSONResponse({"error": f"Invalid path: {exc}"}, status_code=400)

    @api.exception_handler(PermissionError)
    async def forbidden(_request: Request, exc: PermissionError):
        return JSONResponse({"error": str(exc)}, status_code=403)

    async def not_found(_request: Request, exc: Exception):
        return JSONResponse({"error": f"Not found: {exc}"}, status_code=404)

    api.add_exception_handler(NoteNotFound, not_found)
    api.add_exception_handler(ConversationNotFound, not_found)

    from .routes import ROUTERS

    for router in ROUTERS:
        api.include_router(router)

    @api.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def unknown_api(rest: str):
        raise HTTPException(404, f"Unknown API endpoint /api/{rest}")

    _mount_interface(api, static_dir or STATIC_DIR)
    api.add_middleware(SecurityMiddleware, get_config=lambda: core.config,
                       get_extra_hosts=lambda: core.remote.trusted_hosts() if core.config.server.trust_tailscale_name
                       else frozenset(),
                       on_unknown_host=lambda: core.remote.refresh_soon())
    return api


def _mount_interface(api: FastAPI, static_dir: Path) -> None:
    root = static_dir.resolve()
    index = root / "index.html"

    @api.get("/{full_path:path}", include_in_schema=False)
    async def interface(full_path: str):
        if not index.exists():
            return HTMLResponse(FALLBACK_PAGE, headers=NO_CACHE)
        if full_path:
            candidate = (root / full_path).resolve()
            if candidate.is_file() and (candidate == root or root in candidate.parents):
                headers = LONG_CACHE if full_path.startswith("assets/") else NO_CACHE
                if candidate.name == "sw.js":
                    headers = {**NO_CACHE, "Service-Worker-Allowed": "/"}
                media = "application/manifest+json" if candidate.suffix == ".webmanifest" else None
                return FileResponse(candidate, headers=headers, media_type=media)
            if full_path.startswith("assets/"):
                raise HTTPException(404, "Not found")
        return FileResponse(index, headers=NO_CACHE, media_type="text/html")


def serve(core, *, host: str, port: int, log_level: str = "warning", on_started=None) -> None:
    import uvicorn

    api = create_app(core)
    config = uvicorn.Config(api, host=host, port=port, log_level=log_level, server_header=False, proxy_headers=False,
                            timeout_graceful_shutdown=5, access_log=False)
    server = uvicorn.Server(config)
    if on_started is not None:
        original = server.startup

        async def startup(*args, **kwargs):
            await original(*args, **kwargs)
            try:
                on_started()
            except Exception:  # noqa: BLE001
                log.exception("startup callback failed")

        server.startup = startup  # type: ignore[method-assign]
    from ..proclock import ProcessLock

    # Tells other SYNAPSE processes (the MCP server Claude starts) that a server with a file watcher is running.
    lock = ProcessLock(core.paths.run_dir / "server.lock")
    held = lock.acquire()
    try:
        server.run()
    finally:
        if held:
            lock.release()
