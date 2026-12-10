"""Small, dependency-free helpers shared across SYNAPSE."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import secrets
import unicodedata
from typing import Any, Iterable

# Crockford-style base32 alphabet without ambiguous characters (i, l, o, u).
ID_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"

NOTE_ID_PREFIXES = {
    "concept": "knw",
    "entity": "knw",
    "procedure": "prc",
    "analysis": "anl",
    "question": "qst",
    "hypothesis": "hyp",
    "source": "src",
    "document": "doc",
    "conversation": "cnv",
    "research": "rsh",
    "project": "prj",
    "personal": "per",
    "moc": "moc",
    "deck": "dck",
    "course": "crs",
    "system": "sys",
    "note": "nte",
}


def new_id(prefix: str, length: int = 10) -> str:
    """Return a random, URL- and filename-safe identifier such as ``knw_7h2k9d3m1q``."""
    return f"{prefix}_" + "".join(secrets.choice(ID_ALPHABET) for _ in range(length))


def new_block_id(prefix: str = "c", length: int = 8) -> str:
    """Obsidian block identifiers may contain letters, digits and dashes."""
    return f"{prefix}-" + "".join(secrets.choice(ID_ALPHABET) for _ in range(length))


def note_id_for_type(note_type: str) -> str:
    return new_id(NOTE_ID_PREFIXES.get(note_type, "nte"))


def stable_id(prefix: str, *parts: str, length: int = 12) -> str:
    """Deterministic identifier derived from content (used for path-based fallbacks)."""
    digest = hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:length]}"


# --------------------------------------------------------------------------- time

def utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def iso(value: _dt.datetime | None = None) -> str:
    value = value or utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=_dt.timezone.utc)
    return value.astimezone(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: Any) -> _dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, _dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=_dt.timezone.utc)
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day, tzinfo=_dt.timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                parsed = _dt.datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed


def today_str() -> str:
    return utcnow().strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- hashing

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_hash(text: str, n: int = 12) -> str:
    return sha256_text(text)[:n]


# --------------------------------------------------------------------------- json

def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(value: str | bytes | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- names

WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f#^\[\]]')


def safe_filename(title: str, max_len: int = 110, fallback: str = "Untitled") -> str:
    """Turn a title into a filename that is valid on Windows, macOS, Linux and iOS.

    Characters that break Obsidian wikilinks (``#``, ``^``, ``[``, ``]``, ``|``) are removed too.
    """
    text = unicodedata.normalize("NFC", str(title or "")).strip()
    text = _INVALID_FILENAME_CHARS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.rstrip(". ")
    if len(text) > max_len:
        cut = text[:max_len]
        if " " in cut[max_len // 2 :]:
            cut = cut[: cut.rfind(" ")]
        text = cut.rstrip(" .-—,;")
    if not text:
        text = fallback
    if text.split(".")[0].lower() in WINDOWS_RESERVED:
        text = f"{text} (note)"
    return text


def slugify(text: str, max_len: int = 64) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].strip("-") or "item"


def normalize_name(text: str) -> str:
    """Canonical form used to match titles, aliases and wikilink targets."""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = text.replace("_", " ").replace("–", "-").replace("—", "-")
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .")


def truncate(text: str, limit: int, ellipsis: str = "…") -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - len(ellipsis))]
    if " " in cut[int(limit * 0.6) :]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip() + ellipsis


# --------------------------------------------------------------------------- text

STOPWORDS = frozenset(
    """a about above after again against all also am an and any are aren't as at be because been before
    being below between both but by can can't cannot could couldn't did didn't do does doesn't doing don't
    down during each either etc few for from further had hadn't has hasn't have haven't having he her here
    hers herself him himself his how however i if in into is isn't it it's its itself just let's may me might
    more most much must mustn't my myself no nor not now of off on once only or other ought our ours ourselves
    out over own per same shan't she should shouldn't so some such than that that's the their theirs them
    themselves then there there's these they this those through thus to too under until up upon us very via
    was wasn't we were weren't what what's when where which while who whom whose why will with within without
    won't would wouldn't you your yours yourself yourselves
    describe explain tell give show know learn learned previously please could would make makes made
    something anything thing things way ways really particularly especially significantly""".split()
)

_WORD_RE = re.compile(r"[A-Za-z0-9À-ɏͰ-Ͽ][A-Za-z0-9À-ɏͰ-Ͽ'’\-]*")


def tokenize(text: str, *, keep_stopwords: bool = False, min_len: int = 2) -> list[str]:
    tokens = []
    for match in _WORD_RE.finditer(text or ""):
        token = match.group(0).lower().strip("'’-")
        if len(token) < min_len:
            continue
        if not keep_stopwords and token in STOPWORDS:
            continue
        tokens.append(token)
    return tokens


def light_stem(token: str) -> str:
    """A very small English stemmer: enough to match plurals and simple inflections."""
    if len(token) <= 4 or token.isdigit():
        return token
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("xes", "x"), ("ches", "ch"), ("shes", "sh")):
        if token.endswith(suffix):
            return token[: -len(suffix)] + repl
    if token.endswith("s") and not token.endswith(("ss", "us", "is", "sis")):
        return token[:-1]
    return token


_ABBREVIATIONS = (
    "e.g", "i.e", "et al", "fig", "figs", "eq", "ref", "refs", "vs", "approx", "dr", "mr", "mrs", "ms",
    "prof", "no", "vol", "pp", "cf", "ca", "incl", "resp", "sp", "spp", "st", "jr", "sr", "inc", "ltd", "co",
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")


def split_sentences(text: str) -> list[str]:
    """Split prose into sentences while keeping common scientific abbreviations intact."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    pieces = _SENTENCE_SPLIT.split(text)
    sentences: list[str] = []
    for piece in pieces:
        if sentences:
            prev = sentences[-1].rstrip()
            last_word = prev.split(" ")[-1].lower().rstrip(".") if prev else ""
            # Merge when the previous fragment ended with an abbreviation or a single initial.
            if last_word in _ABBREVIATIONS or re.fullmatch(r"[a-z]", last_word or "x") or prev.endswith(" al."):
                sentences[-1] = prev + " " + piece
                continue
        sentences.append(piece.strip())
    return [s for s in sentences if len(s) > 1]


def dedupe_preserve(items: Iterable[Any]) -> list[Any]:
    seen: set[Any] = set()
    out = []
    for item in items:
        key = item.casefold() if isinstance(item, str) else item
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
