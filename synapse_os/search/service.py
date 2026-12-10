"""Hybrid retrieval: full-text (BM25) + semantic vectors + exact names + knowledge-graph expansion.

Every result carries ``reasons`` explaining why it was retrieved (keyword hits, title/alias match,
semantic similarity with the model used, or the graph relationship that pulled it in), so the user can
inspect retrieval decisions. Ranks are fused with Reciprocal Rank Fusion, which needs no score
calibration between very different retrievers.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections import defaultdict

from ..config import PRIVACY_ORDER, SynapseConfig, privacy_rank
from ..db import Database
from ..knowledge.taxonomy import DOMAINS, GROUPS
from ..util import light_stem, loads, normalize_name, tokenize, truncate
from .embeddings import EmbeddingUnavailable, HashEmbedder, build_neural_embedder
from .query import ParsedQuery, fts_expression, parse_query
from .vectors import VectorStore

log = logging.getLogger(__name__)

# Score fusion. Keyword scores are BM25 normalised to the best hit of the query; semantic similarities are
# calibrated per embedder family (lexical hash vectors produce much lower cosines than neural models).
# A note that belongs to the project a question is asked in ranks higher (it is not the only thing searched).
PROJECT_BOOST = 1.35
PROJECT_BONUS = 0.05
W_KEYWORD = 0.55
W_SEMANTIC = {"lexical": 0.25, "neural": 0.45}
W_NAME = {"title": 0.6, "alias": 0.5, "file": 0.4}
SIM_RANGE = {"lexical": (0.12, 0.6), "neural": (0.30, 0.80)}
MIN_SIM = {"lexical": 0.12, "neural": 0.30}
GRAPH_NEW = 0.3       # share of a seed's score given to a note found only through the graph
GRAPH_EXISTING = 0.06  # small boost for a retrieved note that is also connected to another hit
_MARK = re.compile("\x02(.*?)\x03")
NOTE_FIELDS = ("id, path, title, type, domain, domains, tags, aliases, summary, status, evidence, privacy, "
               "importance, created, updated, word_count")


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def calibrate(sim: float, family: str) -> float:
    low, high = SIM_RANGE[family]
    return max(0.0, min(1.0, (sim - low) / (high - low)))


def link_weight(kind: str, status: str | None) -> float:
    if kind == "relation":
        return {"user": 0.9, "accepted": 0.9, "user-verified": 0.95, "proposed": 0.45}.get(status or "", 0.5)
    if kind in ("source_ref", "frontmatter"):
        return 0.6
    return 0.55  # plain wikilink / embed


class SearchService:
    def __init__(self, db: Database, config: SynapseConfig):
        self.db = db
        self.config = config
        self.vectors = VectorStore(db)
        self.lexical = HashEmbedder()
        self.neural = build_neural_embedder(config)
        self._neural_retry_at = 0.0
        self._neural_error: str | None = None
        self._embed_lock = threading.Lock()
        self._coverage_cache: dict[tuple, tuple[int, int]] = {}
        # Imported books (the document library): a function returning the library service, or None while no book
        # has ever been imported. It is set by the application; a search never creates the library by itself.
        self.library = None

    def reload_config(self, config: SynapseConfig) -> None:
        self.config = config
        self.neural = build_neural_embedder(config)
        self._neural_retry_at = 0.0

    # ------------------------------------------------------------------ embedders
    def _neural_ready(self) -> bool:
        return self.neural is not None and time.monotonic() >= self._neural_retry_at

    def _neural_failed(self, exc: Exception) -> None:
        self._neural_error = str(exc)
        self._neural_retry_at = time.monotonic() + 60
        log.info("neural embeddings unavailable, using lexical vectors for now: %s", exc)

    def _coverage(self, collection: str, model: str) -> tuple[int, int]:
        key = (collection, model, self.db.get_meta("index_epoch"), self.db.get_meta("embed_epoch"))
        if key not in self._coverage_cache:
            if len(self._coverage_cache) > 64:
                self._coverage_cache.clear()
            self._coverage_cache[key] = self.vectors.coverage(collection, model)
        return self._coverage_cache[key]

    def ensure_embeddings(self, limit: int = 256, batch: int = 32) -> int:
        """Embed passages, claims and memories that have no vector yet. Called by a background loop."""
        if not self._embed_lock.acquire(blocking=False):
            return 0
        try:
            done = 0
            embedders = [self.lexical] + ([self.neural] if self._neural_ready() else [])
            for emb in embedders:
                for collection in ("chunks", "claims", "memories"):
                    budget = limit - done
                    if budget <= 0:
                        return done
                    todo = self.vectors.missing(collection, emb.name, budget)
                    for start in range(0, len(todo), batch):
                        part = todo[start:start + batch]
                        try:
                            vecs = emb.embed([text for _, text in part], "document")
                        except EmbeddingUnavailable as exc:
                            self._neural_failed(exc)
                            break
                        self.vectors.store(emb.name, [(h, vecs[i]) for i, (h, _) in enumerate(part)])
                        done += len(part)
            return done
        finally:
            self._embed_lock.release()

    def status(self) -> dict:
        out = {"lexical": {"model": self.lexical.name, "coverage": dict(zip(("embedded", "total"),
                                                                            self._coverage("chunks", self.lexical.name)))}}
        if self.neural is not None:
            out["neural"] = {"model": self.neural.name, "ready": self._neural_ready(), "last_error": self._neural_error,
                             "coverage": dict(zip(("embedded", "total"), self._coverage("chunks", self.neural.name)))}
        else:
            out["neural"] = {"model": None, "ready": False,
                             "hint": "Set providers.ollama.embed_model (e.g. nomic-embed-text) or install "
                                     "synapse-os[embeddings] for meaning-based search."}
        return out

    # ------------------------------------------------------------------ filters
    def _expand_domains(self, values: list[str]) -> list[str]:
        out = []
        for value in values:
            key = value.strip().lower()
            if key in GROUPS:
                out.extend(d.key for d in DOMAINS.values() if d.group == key)
            out.append(key)
        return list(dict.fromkeys(out))

    def _where(self, pq: ParsedQuery, privacy_max: str | None = None, alias: str = "n") -> tuple[str, list]:
        a = alias
        clauses: list[str] = []
        params: list = []
        if pq.types:
            clauses.append(f"{a}.type IN ({','.join('?' * len(pq.types))})")
            params += pq.types
        else:
            clauses.append(f"{a}.type != 'system'")
        if pq.domains:
            keys = self._expand_domains(pq.domains)
            marks = ",".join("?" * len(keys))
            clauses.append(f"({a}.domain IN ({marks}) OR EXISTS (SELECT 1 FROM json_each({a}.domains) j "
                           f"WHERE j.value IN ({marks})))")
            params += keys + keys
        for tag in pq.tags:
            tag = tag.lstrip("#")
            clauses.append(f"EXISTS (SELECT 1 FROM json_each({a}.tags) j WHERE j.value = ? OR j.value LIKE ? ESCAPE '\\')")
            params += [tag, _like_escape(tag) + "/%"]
        if pq.projects:
            ids = self._resolve_projects(pq.projects)
            parts = []
            for name in pq.projects:
                parts.append(f"EXISTS (SELECT 1 FROM json_each({a}.projects) j WHERE j.value LIKE ? ESCAPE '\\')")
                params.append("%" + _like_escape(name) + "%")
            if ids:
                marks = ",".join("?" * len(ids))
                parts.append(f"{a}.id IN (SELECT src_id FROM links WHERE rel = 'relevant_to' AND dst_id IN ({marks}))")
                parts.append(f"{a}.id IN ({marks})")
                params += ids + ids
            clauses.append("(" + " OR ".join(parts) + ")")
        if pq.statuses:
            clauses.append(f"{a}.status IN ({','.join('?' * len(pq.statuses))})")
            params += pq.statuses
        if pq.evidence:
            clauses.append(f"{a}.evidence IN ({','.join('?' * len(pq.evidence))})")
            params += pq.evidence
        if pq.privacy:
            clauses.append(f"{a}.privacy IN ({','.join('?' * len(pq.privacy))})")
            params += pq.privacy
        if privacy_max:
            allowed = PRIVACY_ORDER[: privacy_rank(privacy_max) + 1]
            clauses.append(f"COALESCE({a}.privacy, 'personal') IN ({','.join('?' * len(allowed))})")
            params += allowed
        if pq.after:
            clauses.append(f"{a}.created >= ?")
            params.append(pq.after)
        if pq.before:
            clauses.append(f"{a}.created < ?")
            params.append(pq.before)
        return " AND ".join(clauses) or "1=1", params

    def _resolve_projects(self, names: list[str]) -> list[str]:
        ids = []
        for name in names:
            rows = self.db.query("SELECT n.id FROM note_names nn JOIN notes n ON n.id = nn.note_id "
                                 "WHERE nn.name = ? AND n.type = 'project'", (normalize_name(name),))
            ids += [r["id"] for r in rows]
            if self.db.one("SELECT 1 FROM notes WHERE id = ? AND type = 'project'", (name,)):
                ids.append(name)
        return list(dict.fromkeys(ids))

    def _allowed(self, pq: ParsedQuery, privacy_max: str | None) -> set[str]:
        where, params = self._where(pq, privacy_max)
        return {r["id"] for r in self.db.query(f"SELECT n.id FROM notes n WHERE {where}", params)}

    # ------------------------------------------------------------------ retrievers
    def _keyword(self, pq: ParsedQuery, where: str, params: list, k: int) -> list[tuple[str, str, float]]:
        """Return (note_id, snippet, normalised score 0..1) ordered best first."""
        expr = fts_expression(pq)
        if not expr:
            return []
        sql = f"""SELECT notes_fts.note_id AS id,
                         snippet(notes_fts, -1, char(2), char(3), ' … ', 16) AS snip,
                         bm25(notes_fts, 0.0, 10.0, 7.0, 3.0, 1.0) AS bm
                  FROM notes_fts JOIN notes n ON n.id = notes_fts.note_id
                  WHERE notes_fts MATCH ? AND {where}
                  ORDER BY bm LIMIT ?"""
        try:
            rows = self.db.query(sql, (expr, *params, k))
            best = max((-r["bm"] for r in rows), default=0.0)
            return [(r["id"], r["snip"], (-r["bm"] / best) if best > 0 else 0.0) for r in rows]
        except sqlite3.OperationalError as exc:
            log.debug("FTS query failed (%s): %s", expr, exc)
            return []

    def _library(self, pq: ParsedQuery, allowed: set[str], privacy_max: str | None) -> dict[str, dict]:
        """Pages of imported books that match the query, by the note of the book: ``{note_id: {"score", "snippet",
        "pages"}}`` with scores 0..1. A book is searched only if its note passes the same filters as any note (type,
        domain, privacy and the rest), and also its own privacy class."""
        service = self.library() if callable(self.library) else self.library
        expr = fts_expression(pq)
        if service is None or not expr:
            return {}
        try:
            hits = service.search(expr, privacy_max=privacy_max, limit=60)
        except Exception as exc:  # noqa: BLE001 - a problem in the book index must never break a search of the vault
            log.warning("searching the document library failed: %s", exc)
            return {}
        best = max((-h["bm25"] for h in hits), default=0.0)
        out: dict[str, dict] = {}
        for hit in hits:
            nid = hit["note_id"]
            if nid not in allowed:
                continue
            norm = (-hit["bm25"] / best) if best > 0 else 0.0
            entry = out.setdefault(nid, {"score": norm, "snippet": hit["snippet"], "pages": []})
            if len(entry["pages"]) < 5:
                entry["pages"].append({"page": hit["page"], "page_name": hit["page_name"], "section": hit["section"],
                                       "score": round(norm, 3), "snippet": hit["snippet"]})
        return out

    def _names(self, pq: ParsedQuery, allowed: set[str]) -> dict[str, str]:
        if not pq.text:
            return {}
        rows = self.db.query("SELECT note_id, kind FROM note_names WHERE name = ?", (normalize_name(pq.text),))
        return {r["note_id"]: r["kind"] for r in rows if r["note_id"] in allowed}

    def embed_query(self, text: str):
        """Return (vector, embedder) for the best embedder that covers the vault, or (None, None)."""
        candidates = ([self.neural] if self._neural_ready() else []) + [self.lexical]
        for emb in candidates:
            done, total = self._coverage("chunks", emb.name)
            if total == 0 or done == 0 or (emb.neural and done / total < 0.5):
                continue
            try:
                return emb.embed([text], "query")[0], emb
            except EmbeddingUnavailable as exc:
                self._neural_failed(exc)
        return None, None

    def _semantic(self, text: str, allowed: set[str], k: int, collection: str = "chunks", qv=None, emb=None):
        if qv is None:
            qv, emb = self.embed_query(text)
        if qv is None:
            return [], None, None, None
        hits = self.vectors.search(collection, emb.name, qv, k=k * 4, allowed_notes=allowed,
                                   min_sim=MIN_SIM[emb.kind])
        return hits, emb, qv, emb.name

    # ------------------------------------------------------------------ public: notes
    def search(self, query: str, *, limit: int = 20, offset: int = 0, filters: dict | None = None,
               expand: bool = True, semantic: bool = True, privacy_max: str | None = None) -> dict:
        started = time.perf_counter()
        pq = parse_query(query)
        for key, value in (filters or {}).items():
            if value and hasattr(pq, key):
                current = getattr(pq, key)
                if isinstance(current, list):
                    current.extend(value if isinstance(value, list) else [value])
                else:
                    setattr(pq, key, value)
        where, params = self._where(pq, privacy_max)
        allowed = self._allowed(pq, privacy_max)
        scores: dict[str, float] = defaultdict(float)
        reasons: dict[str, list[dict]] = defaultdict(list)
        snippets: dict[str, str] = {}
        best_chunk: dict[str, str] = {}
        book_pages: dict[str, list[dict]] = {}
        model_used = None

        if not pq.terms and not pq.phrases:
            rows = self.db.query(f"SELECT n.id FROM notes n WHERE {where} ORDER BY n.updated DESC LIMIT ? OFFSET ?",
                                 (*params, limit, offset))
            total = self.db.scalar(f"SELECT COUNT(*) FROM notes n WHERE {where}", params)
            results = self._materialise([r["id"] for r in rows], {r["id"]: 1.0 for r in rows},
                                        {r["id"]: [{"kind": "filter", "detail": "matches the filters"}] for r in rows},
                                        {}, {})
            return {"query": query, "parsed": pq.describe(), "total": total, "results": results,
                    "semantic_model": None, "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}

        for rank, (nid, snip, norm) in enumerate(self._keyword(pq, where, params, 120)):
            scores[nid] += W_KEYWORD * norm
            matched = list(dict.fromkeys(m.lower() for m in _MARK.findall(snip or "")))[:8]
            reasons[nid].append({"kind": "keyword", "rank": rank + 1, "score": round(norm, 3), "matched": matched})
            snippets[nid] = snip
        for nid, kind in self._names(pq, allowed).items():
            scores[nid] += W_NAME.get(kind, 0.4)
            reasons[nid].append({"kind": kind if kind in ("title", "alias") else "name",
                                 "detail": f"exact {kind} match"})
        for nid, hit in self._library(pq, allowed, privacy_max).items():
            scores[nid] += W_KEYWORD * hit["score"]
            matched = list(dict.fromkeys(m.lower() for m in _MARK.findall(hit["snippet"] or "")))[:8]
            reasons[nid].append({"kind": "library", "score": round(hit["score"], 3), "matched": matched,
                                 "pages": [p["page_name"] for p in hit["pages"]],
                                 "detail": "pages of this book contain the words"})
            snippets[nid] = hit["snippet"]  # for a book the page is the substance; its note only describes it
            book_pages[nid] = hit["pages"]
        if semantic and pq.text:
            hits, emb, _qv, model_used = self._semantic(pq.text, allowed, 80)
            seen: set[str] = set()
            for chunk_id, nid, sim in hits:
                if nid in seen:
                    continue
                seen.add(nid)
                scores[nid] += W_SEMANTIC[emb.kind] * calibrate(sim, emb.kind)
                reasons[nid].append({"kind": "semantic", "similarity": round(sim, 3), "model": model_used,
                                     "rank": len(seen), "chunk_id": chunk_id})
                best_chunk[nid] = chunk_id
                if len(seen) >= 80:
                    break

        if expand and scores:
            self._expand(scores, reasons, allowed)

        ordered = sorted(scores, key=lambda n: -scores[n])
        total = len(ordered)
        page = ordered[offset:offset + limit]
        results = self._materialise(page, scores, reasons, snippets, best_chunk, book_pages)
        return {"query": query, "parsed": pq.describe(), "total": total, "results": results,
                "semantic_model": model_used, "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}

    def _expand(self, scores: dict, reasons: dict, allowed: set[str], seeds_n: int = 6) -> None:
        seeds = sorted(scores, key=lambda n: -scores[n])[:seeds_n]
        if not seeds:
            return
        marks = ",".join("?" * len(seeds))
        rows = self.db.query(
            f"""SELECT l.src_id, l.dst_id, l.rel, l.kind, l.status, l.reversed, s.title AS src_title, d.title AS dst_title
                FROM links l JOIN notes s ON s.id = l.src_id JOIN notes d ON d.id = l.dst_id
                WHERE (l.src_id IN ({marks}) OR l.dst_id IN ({marks})) AND l.dst_id IS NOT NULL
                  AND COALESCE(l.status, '') NOT IN ('rejected')""", (*seeds, *seeds))
        additions: dict[str, tuple[float, dict]] = {}
        for r in rows:
            if r["src_id"] in seeds:
                seed, other, direction, seed_title = r["src_id"], r["dst_id"], "out", r["src_title"]
            else:
                seed, other, direction, seed_title = r["dst_id"], r["src_id"], "in", r["dst_title"]
            if other == seed or other not in allowed:
                continue
            if r["reversed"]:  # written from the other end ("caused_by"): the relation points the other way
                direction = "in" if direction == "out" else "out"
            share = GRAPH_EXISTING if other in scores else GRAPH_NEW
            value = scores[seed] * link_weight(r["kind"], r["status"]) * share
            reason = {"kind": "graph", "via_id": seed, "via_title": seed_title, "rel": r["rel"],
                      "direction": direction, "status": r["status"]}
            if other not in additions or additions[other][0] < value:
                additions[other] = (value, reason)
        for nid, (value, reason) in additions.items():
            scores[nid] += value
            reasons[nid].append(reason)

    def _materialise(self, ids: list[str], scores: dict, reasons: dict, snippets: dict, best_chunk: dict,
                     book_pages: dict | None = None) -> list[dict]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = {r["id"]: r for r in self.db.query(f"SELECT {NOTE_FIELDS} FROM notes WHERE id IN ({marks})", ids)}
        chunk_rows = {}
        need = [best_chunk[i] for i in ids if i in best_chunk]
        if need:
            cm = ",".join("?" * len(need))
            chunk_rows = {r["id"]: r for r in self.db.query(f"SELECT id, heading, text FROM chunks WHERE id IN ({cm})", need)}
        top = max((scores.get(i, 0) for i in ids), default=1.0) or 1.0
        out = []
        for nid in ids:
            row = rows.get(nid)
            if row is None:
                continue
            chunk = chunk_rows.get(best_chunk.get(nid, ""))
            snippet = snippets.get(nid)
            if not snippet and chunk is not None:
                snippet = truncate(chunk["text"], 260)
            if not snippet:
                snippet = truncate(row["summary"] or "", 260)
            pages = (book_pages or {}).get(nid)
            heading = chunk["heading"] if chunk is not None else None
            if pages:  # a book: say which page the best match is on
                heading = " · ".join(x for x in (pages[0]["page_name"], pages[0]["section"]) if x)
            out.append({
                "id": nid, "title": row["title"], "path": row["path"], "type": row["type"], "domain": row["domain"],
                "domains": loads(row["domains"], []), "tags": loads(row["tags"], []), "summary": row["summary"],
                "status": row["status"], "evidence": row["evidence"], "privacy": row["privacy"],
                "importance": row["importance"], "created": row["created"], "updated": row["updated"],
                "score": round(scores.get(nid, 0) / top, 4), "raw_score": round(scores.get(nid, 0), 6),
                "snippet": snippet, "passage_heading": heading, "pages": pages or [],
                "reasons": reasons.get(nid, []),
            })
        return out

    # ------------------------------------------------------------------ public: other collections
    def _fused_collection(self, query: str, collection: str, fts_sql: str, fts_params: tuple, limit: int,
                          allowed: set[str] | None) -> tuple[list[str], dict, dict]:
        pq = parse_query(query)
        expr = fts_expression(pq, prefix_last=False)
        scores: dict[str, float] = defaultdict(float)
        why: dict[str, list] = defaultdict(list)
        if expr:
            try:
                rows = self.db.query(fts_sql, (expr, *fts_params))
                best = max((-r["bm"] for r in rows), default=0.0)
                for rank, row in enumerate(rows):
                    norm = (-row["bm"] / best) if best > 0 else 0.0
                    scores[row["id"]] += W_KEYWORD * norm
                    why[row["id"]].append({"kind": "keyword", "rank": rank + 1, "score": round(norm, 3)})
            except sqlite3.OperationalError:
                pass
        if pq.text:
            qv, emb = self.embed_query(pq.text)
            if qv is not None:
                hits = self.vectors.search(collection, emb.name, qv, k=limit * 3,
                                           allowed_notes=allowed, min_sim=MIN_SIM[emb.kind])
                for item_id, _nid, sim in hits:
                    scores[item_id] += W_SEMANTIC[emb.kind] * calibrate(sim, emb.kind)
                    why[item_id].append({"kind": "semantic", "similarity": round(sim, 3), "model": emb.name})
        ordered = sorted(scores, key=lambda i: -scores[i])[:limit]
        return ordered, scores, why

    def search_claims(self, query: str, *, limit: int = 20, privacy_max: str | None = None,
                      statuses: list[str] | None = None) -> list[dict]:
        allowed = self._allowed(ParsedQuery(), privacy_max)
        sql = """SELECT claims_fts.claim_id AS id, bm25(claims_fts) AS bm FROM claims_fts
                 JOIN claims c ON c.id = claims_fts.claim_id
                 WHERE claims_fts MATCH ? ORDER BY bm LIMIT 80"""
        ordered, scores, why = self._fused_collection(query, "claims", sql, (), limit * 2, allowed)
        if not ordered:
            return []
        marks = ",".join("?" * len(ordered))
        rows = {r["id"]: r for r in self.db.query(
            f"""SELECT c.*, n.title AS note_title, n.path AS note_path, n.privacy AS privacy, n.type AS note_type
                FROM claims c JOIN notes n ON n.id = c.note_id WHERE c.id IN ({marks})""", ordered)}
        out = []
        for cid in ordered:
            r = rows.get(cid)
            if r is None or r["note_id"] not in allowed or (statuses and r["status"] not in statuses):
                continue
            out.append({"id": cid, "text": r["text"], "status": r["status"], "evidence": r["evidence"],
                        "confidence": r["confidence"], "sources": loads(r["sources"], []), "by": r["by"],
                        "note_id": r["note_id"], "note_title": r["note_title"], "note_path": r["note_path"],
                        "block_id": r["block_id"], "privacy": r["privacy"], "score": round(scores[cid], 6),
                        "reasons": why[cid]})
        return out[:limit]

    def search_memories(self, query: str, *, kinds: list[str] | None = None, limit: int = 20,
                        privacy_max: str | None = None) -> list[dict]:
        allowed = self._allowed(ParsedQuery(), privacy_max) | {None}
        sql = """SELECT memories_fts.memory_id AS id, bm25(memories_fts) AS bm FROM memories_fts
                 WHERE memories_fts MATCH ? ORDER BY bm LIMIT 80"""
        ordered, scores, why = self._fused_collection(query, "memories", sql, (), limit * 2, None)
        if not ordered:
            return []
        marks = ",".join("?" * len(ordered))
        rows = {r["id"]: r for r in self.db.query(
            f"""SELECT m.*, n.title AS note_title, n.path AS note_path FROM memories m
                LEFT JOIN notes n ON n.id = m.note_id WHERE m.id IN ({marks})""", ordered)}
        out = []
        for mid in ordered:
            r = rows.get(mid)
            if r is None or (kinds and r["kind"] not in kinds) or r["note_id"] not in allowed:
                continue
            if privacy_max and privacy_rank(r["privacy"]) > privacy_rank(privacy_max):
                continue
            out.append({"id": mid, "kind": r["kind"], "text": r["text"], "note_id": r["note_id"],
                        "note_title": r["note_title"], "note_path": r["note_path"], "created": r["created"],
                        "updated": r["updated"], "privacy": r["privacy"], "score": round(scores[mid], 6),
                        "reasons": why[mid]})
        return out[:limit]

    def search_messages(self, query: str, *, limit: int = 10, exclude_conversation: str | None = None) -> list[dict]:
        pq = parse_query(query)
        expr = fts_expression(pq, prefix_last=False)
        if not expr:
            return []
        try:
            rows = self.db.query(
                """SELECT m.id, m.conversation_id, m.role, m.created, c.title AS conversation_title,
                          snippet(messages_fts, 2, char(2), char(3), ' … ', 18) AS snip
                   FROM messages_fts JOIN messages m ON m.id = messages_fts.message_id
                   JOIN conversations c ON c.id = m.conversation_id
                   WHERE messages_fts MATCH ? AND c.private = 0 AND (? IS NULL OR c.id != ?)
                   ORDER BY bm25(messages_fts) LIMIT ?""", (expr, exclude_conversation, exclude_conversation, limit * 3))
        except sqlite3.OperationalError:
            return []
        out, per_conv = [], defaultdict(int)
        for r in rows:
            if per_conv[r["conversation_id"]] >= 2:
                continue
            per_conv[r["conversation_id"]] += 1
            out.append({"message_id": r["id"], "conversation_id": r["conversation_id"], "role": r["role"],
                        "conversation_title": r["conversation_title"], "created": r["created"], "snippet": r["snip"]})
        return out[:limit]

    def search_everything(self, query: str, *, limit: int = 12) -> dict:
        pq = parse_query(query)
        scopes = set(pq.scopes) or {"notes", "claims", "conversations", "memories"}
        out: dict = {"query": query}
        if "notes" in scopes or "sources" in scopes:
            filters = {"types": ["source", "document"]} if scopes == {"sources"} else None
            out["notes"] = self.search(query, limit=limit, filters=filters)
        if "claims" in scopes:
            out["claims"] = self.search_claims(pq.text or query, limit=limit)
        if "conversations" in scopes:
            out["conversations"] = self.search_messages(pq.text or query, limit=limit)
        if "memories" in scopes:
            out["memories"] = self.search_memories(pq.text or query, limit=limit)
        return out

    # ------------------------------------------------------------------ retrieval for answering
    def best_passages(self, note_id: str, query: str, n: int = 2, prefer_chunk: str | None = None) -> list[dict]:
        rows = self.db.query("SELECT id, heading, text FROM chunks WHERE note_id = ? ORDER BY ord", (note_id,))
        if not rows:
            return []
        terms = {light_stem(t) for t in tokenize(query)}

        def score(row) -> float:
            words = [light_stem(t) for t in tokenize(row["text"])]
            if not words:
                return 0.0
            hits = sum(1 for w in words if w in terms)
            return hits / (len(words) ** 0.5) + (5.0 if row["id"] == prefer_chunk else 0.0) + (0.05 if row is rows[0] else 0)

        ranked = sorted(rows, key=score, reverse=True)[:n]
        return [{"chunk_id": r["id"], "heading": r["heading"], "text": r["text"]} for r in ranked]

    def project_members(self, project: str, privacy_max: str | None = None) -> set[str]:
        """The project note and every note that belongs to it (frontmatter ``projects`` or a relevant_to link)."""
        pq = parse_query("")
        pq.projects = [project]
        return self._allowed(pq, privacy_max)

    def retrieve(self, question: str, *, k_notes: int = 6, k_claims: int = 10, k_memories: int = 8,
                 k_messages: int = 5, privacy_max: str | None = None, exclude_conversation: str | None = None,
                 project: str | None = None, hidden_ids: set[str] | None = None,
                 hidden_conversations: set[str] | None = None) -> dict:
        """Gather what the vault already knows about a question (step 2-3 of the research pipeline).

        With a project, the project's own notes are ranked higher but the rest of the vault stays available:
        knowledge from other projects is shared, not walled off. ``hidden_ids`` / ``hidden_conversations``
        (notes of isolated projects) are left out entirely.
        """
        hidden = set(hidden_ids or ())
        hidden_convs = set(hidden_conversations or ())
        pool = k_notes * 2 + len(hidden)
        notes = self.search(question, limit=pool, privacy_max=privacy_max)
        results = [r for r in notes["results"] if r["id"] not in hidden]
        if project:
            members = self.project_members(project, privacy_max)
            scoped = self.search(question, limit=k_notes, privacy_max=privacy_max, filters={"projects": [project]})
            seen = {r["id"] for r in results}
            results += [r for r in scoped["results"] if r["id"] not in seen and r["id"] not in hidden]
            for r in results:
                if r["id"] in members:
                    r["raw_score"] = r.get("raw_score", r.get("score", 0)) * PROJECT_BOOST + PROJECT_BONUS
                    r["reasons"] = [*r.get("reasons", []), {"kind": "project", "detail": "part of this project"}]
            results.sort(key=lambda r: -float(r.get("raw_score", r.get("score", 0)) or 0))
            top = max((float(r.get("raw_score") or 0) for r in results), default=0) or 1.0
            for r in results:
                r["score"] = round(float(r.get("raw_score") or 0) / top, 4)
        results = results[:k_notes]
        service = self.library() if callable(self.library) else self.library
        expr = fts_expression(parse_query(question))
        for item in results:
            prefer = None
            for reason in item["reasons"]:
                if reason["kind"] == "semantic":
                    prefer = reason.get("chunk_id")
            if item.get("pages") and service is not None and expr:
                # an imported book: the pages that matched, each cut to the part around the match
                item["passages"] = service.passages(item["id"], expr, limit=2)
            else:
                item["passages"] = self.best_passages(item["id"], question, n=2, prefer_chunk=prefer)
        claims = self.search_claims(question, limit=k_claims + 4 if hidden else k_claims, privacy_max=privacy_max)
        memories = self.search_memories(question, limit=k_memories + 4 if hidden else k_memories, privacy_max=privacy_max)
        messages = self.search_messages(question, limit=k_messages + 4 if hidden_convs else k_messages,
                                        exclude_conversation=exclude_conversation)
        return {
            "question": question,
            "notes": results,
            "claims": [c for c in claims if c.get("note_id") not in hidden][:k_claims],
            "memories": [m for m in memories if m.get("note_id") not in hidden][:k_memories],
            "conversations": [m for m in messages if m.get("conversation_id") not in hidden_convs][:k_messages],
            "semantic_model": notes["semantic_model"],
        }
