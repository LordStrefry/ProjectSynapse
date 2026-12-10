"""Vector storage and nearest-neighbour search.

Vectors live in SQLite (``embedding_cache``, keyed by the SHA-256 of the embedded text and the model
name), so identical text is embedded once and nothing is lost when an index is rebuilt. Search uses an
in-memory float32 matrix per (collection, model) and exact cosine similarity with numpy. Exact search
over tens of thousands of passages takes milliseconds; an approximate index (HNSW) can be added behind
the same interface if a vault ever grows past a few hundred thousand passages.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

import numpy as np

from ..db import Database
from ..util import iso

# collection -> SQL returning (item_id, note_id, text_hash, text)
COLLECTIONS = {
    "chunks": "SELECT id, note_id, hash, text FROM chunks",
    "claims": "SELECT id, note_id, hash, text FROM claims WHERE hash IS NOT NULL",
    "memories": "SELECT id, note_id, hash, text FROM memories WHERE hash IS NOT NULL",
}
_HASH_ONLY = {
    "chunks": "SELECT id, note_id, hash FROM chunks",
    "claims": "SELECT id, note_id, hash FROM claims WHERE hash IS NOT NULL",
    "memories": "SELECT id, note_id, hash FROM memories WHERE hash IS NOT NULL",
}
_TABLE = {"chunks": "chunks", "claims": "claims", "memories": "memories"}


@dataclass
class Loaded:
    epoch: tuple
    item_ids: list[str] = field(default_factory=list)
    note_ids: list[str] = field(default_factory=list)
    matrix: np.ndarray | None = None
    total: int = 0


class VectorStore:
    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.RLock()
        self._vectors: dict[str, dict[str, np.ndarray]] = {}  # model -> text_hash -> vector
        self._loaded: dict[tuple[str, str], Loaded] = {}

    # ------------------------------------------------------------------ persistence
    def _epoch(self) -> tuple:
        return (self.db.get_meta("index_epoch") or "0", self.db.get_meta("embed_epoch") or "0")

    def store(self, model: str, items: list[tuple[str, np.ndarray]]) -> None:
        if not items:
            return
        now = iso()
        with self.db.transaction():
            self.db.executemany(
                "INSERT OR REPLACE INTO embedding_cache(text_hash, model, dim, vector, created) VALUES(?,?,?,?,?)",
                [(h, model, int(v.shape[0]), np.asarray(v, dtype=np.float32).tobytes(), now) for h, v in items],
            )
        with self._lock:
            cache = self._vectors.setdefault(model, {})
            for h, v in items:
                cache[h] = np.asarray(v, dtype=np.float32)
        self.db.bump_epoch("embed_epoch")

    def missing(self, collection: str, model: str, limit: int) -> list[tuple[str, str]]:
        """Return up to ``limit`` (text_hash, text) pairs of the collection that have no vector yet."""
        table = _TABLE[collection]
        rows = self.db.query(
            f"""SELECT t.hash AS hash, MIN(t.text) AS text FROM {table} t
                WHERE t.hash IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM embedding_cache e WHERE e.text_hash = t.hash AND e.model = ?)
                GROUP BY t.hash LIMIT ?""",
            (model, limit),
        )
        return [(r["hash"], r["text"]) for r in rows]

    def coverage(self, collection: str, model: str) -> tuple[int, int]:
        table = _TABLE[collection]
        total = self.db.scalar(f"SELECT COUNT(DISTINCT hash) FROM {table} WHERE hash IS NOT NULL") or 0
        done = self.db.scalar(
            f"""SELECT COUNT(DISTINCT t.hash) FROM {table} t JOIN embedding_cache e
                ON e.text_hash = t.hash AND e.model = ?""", (model,)) or 0
        return int(done), int(total)

    def models(self) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT model, dim, COUNT(*) AS vectors FROM embedding_cache GROUP BY model, dim ORDER BY vectors DESC")]

    def garbage_collect(self) -> int:
        """Delete cached vectors whose text no longer exists anywhere (deleted or edited notes)."""
        before = self.db.scalar("SELECT COUNT(*) FROM embedding_cache") or 0
        self.db.execute(
            """DELETE FROM embedding_cache WHERE text_hash NOT IN (SELECT hash FROM chunks)
               AND text_hash NOT IN (SELECT hash FROM claims WHERE hash IS NOT NULL)
               AND text_hash NOT IN (SELECT hash FROM memories WHERE hash IS NOT NULL)""")
        after = self.db.scalar("SELECT COUNT(*) FROM embedding_cache") or 0
        with self._lock:
            self._vectors.clear()
            self._loaded.clear()
        return int(before - after)

    def forget_hashes(self, hashes: list[str]) -> None:
        if not hashes:
            return
        with self.db.transaction():
            self.db.executemany("DELETE FROM embedding_cache WHERE text_hash = ?", [(h,) for h in hashes])
        with self._lock:
            for cache in self._vectors.values():
                for h in hashes:
                    cache.pop(h, None)
            self._loaded.clear()

    # ------------------------------------------------------------------ in-memory index
    def _fetch(self, model: str, hashes: list[str]) -> None:
        cache = self._vectors.setdefault(model, {})
        need = [h for h in hashes if h not in cache]
        for start in range(0, len(need), 500):
            batch = need[start:start + 500]
            marks = ",".join("?" * len(batch))
            for row in self.db.query(
                    f"SELECT text_hash, vector FROM embedding_cache WHERE model = ? AND text_hash IN ({marks})",
                    (model, *batch)):
                cache[row["text_hash"]] = np.frombuffer(row["vector"], dtype=np.float32)

    def load(self, collection: str, model: str) -> Loaded:
        epoch = self._epoch()
        key = (collection, model)
        with self._lock:
            current = self._loaded.get(key)
            if current is not None and current.epoch == epoch:
                return current
            rows = self.db.query(_HASH_ONLY[collection])
            self._fetch(model, list({r["hash"] for r in rows if r["hash"]}))
            cache = self._vectors.get(model, {})
            item_ids, note_ids, vectors = [], [], []
            dim = None
            for r in rows:
                vec = cache.get(r["hash"])
                if vec is None:
                    continue
                if dim is None:
                    dim = vec.shape[0]
                if vec.shape[0] != dim:
                    continue
                item_ids.append(r["id"])
                note_ids.append(r["note_id"])
                vectors.append(vec)
            matrix = np.vstack(vectors).astype(np.float32, copy=False) if vectors else None
            loaded = Loaded(epoch=epoch, item_ids=item_ids, note_ids=note_ids, matrix=matrix, total=len(rows))
            self._loaded[key] = loaded
            return loaded

    def search(self, collection: str, model: str, query_vec: np.ndarray, k: int = 50,
               allowed_notes: set[str] | None = None, min_sim: float = 0.0) -> list[tuple[str, str, float]]:
        loaded = self.load(collection, model)
        if loaded.matrix is None or not loaded.item_ids:
            return []
        q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        if q.shape[0] != loaded.matrix.shape[1]:
            return []
        sims = loaded.matrix @ q
        if allowed_notes is not None:
            mask = np.fromiter((nid in allowed_notes for nid in loaded.note_ids), dtype=bool, count=len(loaded.note_ids))
            sims = np.where(mask, sims, -1.0)
        k = min(k, sims.shape[0])
        idx = np.argpartition(-sims, k - 1)[:k]
        idx = idx[np.argsort(-sims[idx])]
        return [(loaded.item_ids[i], loaded.note_ids[i], float(sims[i])) for i in idx if sims[i] > min_sim]
