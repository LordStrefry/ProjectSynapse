"""A polite HTTP client for research sources.

* Per-host minimum intervals (rate limits published by each service, rounded conservatively).
* Response cache in SQLite (``http_cache``) so repeated questions do not hit services again.
* ``robots.txt`` is honoured for general web pages (documented APIs are meant for programs).
* Size limits, timeouts and limited retries that respect ``Retry-After``.
* Every outbound request is written to the transmissions ledger (host, purpose, query) - never your
  notes. Requests run only when the user asked a question or approved research.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import threading
import time
import urllib.robotparser
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse

import httpx

from .. import __version__
from ..db import Database
from ..util import iso, parse_iso, utcnow

log = logging.getLogger(__name__)

MAX_BYTES = 15 * 1024 * 1024
MAX_RETRY_WAIT = 4.0
HOST_INTERVALS = {
    "export.arxiv.org": 3.1,              # arXiv API manual: at most one request every three seconds
    "api.semanticscholar.org": 1.1,       # shared unauthenticated pool
    "eutils.ncbi.nlm.nih.gov": 0.35,      # 3 requests/second without an API key
    "www.ebi.ac.uk": 0.15,
    "api.openalex.org": 0.12,
    "api.crossref.org": 0.1,
    "clinicaltrials.gov": 0.2,
    "en.wikipedia.org": 0.1,
    "api.fda.gov": 0.3,
}
DEFAULT_INTERVAL = 0.5

# Set while serving a private conversation: requests are still logged (host and purpose) but without
# their query text, and responses are not written to the on-disk cache.
PRIVATE_SCOPE: contextvars.ContextVar[bool] = contextvars.ContextVar("synapse_private_scope", default=False)


@contextlib.contextmanager
def private_scope(active: bool = True):
    token = PRIVATE_SCOPE.set(bool(active))
    try:
        yield
    finally:
        PRIVATE_SCOPE.reset(token)


class RequestBudget:
    """How many outside requests a research task may still make. Shared by the threads of one task."""

    def __init__(self, limit: int | None, *, used: int = 0):
        self.limit = limit
        self.used = used
        self.hosts: dict[str, int] = {}
        self._lock = threading.Lock()

    @property
    def exhausted(self) -> bool:
        return self.limit is not None and self.used >= self.limit

    def spend(self, host: str) -> None:
        with self._lock:
            if self.limit is not None and self.used >= self.limit:
                raise BudgetExhausted(f"this research task has used all {self.limit} of its outside requests")
            self.used += 1
            self.hosts[host] = self.hosts.get(host, 0) + 1


# Set while a NOCTURNE task runs: every request that leaves the computer (cache hits do not) is counted against it.
REQUEST_BUDGET: contextvars.ContextVar[RequestBudget | None] = contextvars.ContextVar("synapse_request_budget",
                                                                                      default=None)


@contextlib.contextmanager
def request_budget(budget: RequestBudget | None):
    token = REQUEST_BUDGET.set(budget)
    try:
        yield budget
    finally:
        REQUEST_BUDGET.reset(token)


class NetworkUnavailable(RuntimeError):
    """No route to the service (offline, DNS failure, blocked by a firewall/proxy)."""


class BudgetExhausted(NetworkUnavailable):
    """A research task reached its limit of outside requests (treated like an unreachable source)."""


class SourceHTTPError(RuntimeError):
    def __init__(self, status: int, url: str, detail: str = ""):
        self.status = status
        super().__init__(f"HTTP {status} from {urlparse(url).netloc} {detail}".strip())


def retry_delay(value: str, attempt: int) -> float:
    """Read Retry-After as seconds or an HTTP date, with bounded fallback backoff."""
    value = value.strip()
    if value.isascii() and value.replace(".", "", 1).isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is not None:
            return max(0.0, (when - utcnow()).total_seconds())
    except (ValueError, OverflowError, TypeError):
        pass
    return min(2.0 * attempt, MAX_RETRY_WAIT)


class RobotsDisallowed(RuntimeError):
    pass


@dataclass
class Response:
    url: str
    status: int
    headers: dict
    body: bytes
    from_cache: bool = False

    def json(self):
        return json.loads(self.body.decode("utf-8", errors="replace"))

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class PoliteClient:
    def __init__(self, db: Database, sentinel, config, transport: httpx.BaseTransport | None = None):
        self.db = db
        self.sentinel = sentinel
        self.config = config
        self.transport = transport
        self._last: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._robots: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}
        self._guard = threading.Lock()

    # ------------------------------------------------------------------ helpers
    @property
    def user_agent(self) -> str:
        email = self.config.privacy.contact_email.strip()
        contact = f"; mailto:{email}" if email else ""
        return f"SYNAPSE/{__version__} (personal research assistant{contact})"

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(host, threading.Lock())

    def _wait_turn(self, host: str, interval: float | None = None) -> None:
        gap = interval if interval is not None else HOST_INTERVALS.get(host, DEFAULT_INTERVAL)
        last = self._last.get(host, 0.0)
        delay = last + gap - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last[host] = time.monotonic()

    @staticmethod
    def cache_key(method: str, url: str, body: bytes | None) -> str:
        return hashlib.sha256(method.encode() + b" " + url.encode() + b"\n" + (body or b"")).hexdigest()

    def _cached(self, key: str) -> Response | None:
        row = self.db.one("SELECT url, status, headers, body, expires FROM http_cache WHERE key = ?", (key,))
        if not row:
            return None
        expires = parse_iso(row["expires"])
        if expires and expires < utcnow():
            return None
        return Response(row["url"], row["status"], json.loads(row["headers"] or "{}"), row["body"] or b"", from_cache=True)

    def _store(self, key: str, resp: Response, ttl_hours: float) -> None:
        expires = iso(utcnow() + __import__("datetime").timedelta(hours=ttl_hours))
        self.db.execute(
            "INSERT OR REPLACE INTO http_cache(key, url, status, headers, body, fetched, expires) VALUES(?,?,?,?,?,?,?)",
            (key, resp.url, resp.status, json.dumps(resp.headers), resp.body, iso(), expires))

    def _client(self, follow_redirects: bool = True, timeout: float | None = None) -> httpx.Client:
        return httpx.Client(timeout=httpx.Timeout(timeout or self.config.research.timeout_seconds, connect=10.0),
                            follow_redirects=follow_redirects, headers={"User-Agent": self.user_agent},
                            transport=self.transport)

    # ------------------------------------------------------------------ robots.txt
    def robots_allows(self, url: str) -> bool:
        if not self.config.research.respect_robots_txt:
            return True
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        cached = self._robots.get(base)
        if cached is None or time.monotonic() - cached[0] > 3600:
            parser = urllib.robotparser.RobotFileParser()
            try:
                with self._client() as client:
                    resp = client.get(base + "/robots.txt")
                if resp.status_code in (401, 403):
                    parser = None  # robots.txt itself forbidden: treat as disallow-all (RFC 9309 guidance)
                elif resp.status_code >= 400:
                    parser.parse([])  # no robots.txt: everything allowed
                else:
                    parser.parse(resp.text.splitlines())
            except httpx.HTTPError:
                parser.parse([])
            cached = (time.monotonic(), parser)
            self._robots[base] = cached
        parser = cached[1]
        if parser is None:
            return False
        return parser.can_fetch(self.user_agent, url)

    # ------------------------------------------------------------------ requests
    def get(self, url: str, *, params: dict | None = None, headers: dict | None = None, purpose: str = "research",
            summary: str = "", ttl_hours: float | None = None, check_robots: bool = False,
            interval: float | None = None, retries: int = 1, secret_params: tuple[str, ...] = (),
            follow_redirects: bool = True, timeout: float | None = None) -> Response:
        """GET with politeness, logging and caching. With ``follow_redirects=False`` a 3xx response is returned
        as is, so callers fetching user-supplied URLs can vet each hop before following it."""
        full = url + ("?" + urlencode(params, doseq=True) if params else "")
        private = PRIVATE_SCOPE.get()
        logged_url = full
        if secret_params and params:
            redacted = {k: ("***" if k in secret_params else v) for k, v in params.items()}
            logged_url = url + "?" + urlencode(redacted, doseq=True)
        key = self.cache_key("GET", logged_url, None)
        ttl = self.config.research.cache_ttl_hours if ttl_hours is None else ttl_hours
        if private:
            summary = "(private conversation)"
        if ttl > 0:
            hit = self._cached(key)
            if hit is not None:
                return hit
        host = urlparse(full).netloc
        if check_robots and not self.robots_allows(full):
            self.sentinel.log_transmission(channel="research", destination=host, purpose=purpose, summary=summary,
                                           allowed=False, reason="robots.txt disallows this URL")
            raise RobotsDisallowed(f"robots.txt of {host} disallows fetching this page")
        budget = REQUEST_BUDGET.get()
        attempt = 0
        while True:
            with self._host_lock(host):
                if budget is not None:
                    budget.spend(host)
                self._wait_turn(host, interval)
                self.sentinel.log_transmission(channel="research", destination=host, purpose=purpose,
                                               summary=summary or logged_url[:200], bytes_out=len(logged_url))
                try:
                    with self._client(follow_redirects, timeout) as client:
                        with client.stream("GET", full, headers=headers or {}) as resp:
                            chunks, size = [], 0
                            for chunk in resp.iter_bytes():
                                size += len(chunk)
                                if size > MAX_BYTES:
                                    raise SourceHTTPError(413, full, "response too large")
                                chunks.append(chunk)
                            result = Response(str(resp.url), resp.status_code,
                                              {k.lower(): v for k, v in resp.headers.items()}, b"".join(chunks))
                except (httpx.ConnectError, httpx.ProxyError, httpx.ConnectTimeout) as exc:
                    raise NetworkUnavailable(f"cannot reach {host}: {type(exc).__name__}") from exc
                except httpx.TimeoutException as exc:
                    raise NetworkUnavailable(f"{host} timed out") from exc
            if result.status in (429, 502, 503, 504) and attempt < retries:
                attempt += 1
                wait = retry_delay(result.headers.get("retry-after", ""), attempt)
                if wait > MAX_RETRY_WAIT:
                    raise SourceHTTPError(result.status, logged_url,
                                          f"asked to retry after {wait:g}s; skipped this source for now")
                if budget is not None and budget.exhausted:
                    raise BudgetExhausted(f"this research task has used all {budget.limit} of its outside requests")
                time.sleep(wait)
                continue
            if result.status == 403 and "agent proxy" in result.text.lower():
                raise NetworkUnavailable(f"{host} is blocked by this network's proxy")
            if result.status >= 400:
                raise SourceHTTPError(result.status, full if not secret_params else logged_url, result.text[:200])
            if ttl > 0 and not private:
                cached = Response(logged_url if secret_params else result.url, result.status, result.headers, result.body)
                self._store(key, cached, ttl)
            return result

    def get_json(self, url: str, **kw):
        return self.get(url, **kw).json()

    def purge_cache(self) -> int:
        before = self.db.scalar("SELECT COUNT(*) FROM http_cache") or 0
        self.db.execute("DELETE FROM http_cache WHERE expires < ?", (iso(),))
        return int(before - (self.db.scalar("SELECT COUNT(*) FROM http_cache") or 0))
