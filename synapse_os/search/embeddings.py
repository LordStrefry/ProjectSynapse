"""Text embedders.

* :class:`HashEmbedder` - always available, no download, deterministic. Feature hashing of words,
  word pairs and sub-word fragments. Captures lexical and morphological overlap, not synonyms.
* :class:`OllamaEmbedder` - neural embeddings from a local Ollama server (e.g. ``nomic-embed-text``).
* :class:`Model2VecEmbedder` - small static neural embeddings in pure Python (optional extra).
* :class:`SentenceTransformersEmbedder` - if the user installed sentence-transformers themselves.

All embedders return L2-normalised float32 matrices, so a dot product is the cosine similarity.
Nothing here sends data to the internet: Ollama runs on this computer; model2vec downloads only its
model files (never your text) the first time it is used.
"""

from __future__ import annotations

import importlib.util
import logging
import math
import threading
import zlib

import numpy as np

from ..util import light_stem, tokenize

log = logging.getLogger(__name__)


class EmbeddingUnavailable(RuntimeError):
    """The embedder cannot produce vectors right now (server down, model missing ...)."""


def _normalise(arr: np.ndarray) -> np.ndarray:
    arr = np.asarray(arr, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return arr / norms


class HashEmbedder:
    kind = "lexical"
    neural = False

    def __init__(self, dim: int = 512):
        self.dim = dim
        self.name = f"hash-v1-{dim}"

    @staticmethod
    def features(text: str) -> dict[str, float]:
        words = [light_stem(t) for t in tokenize(text)]
        feats: dict[str, float] = {}
        for word in words:
            feats["w:" + word] = feats.get("w:" + word, 0.0) + 1.0
            padded = f"<{word}>"
            if len(padded) > 5:
                for i in range(len(padded) - 3):
                    key = "c:" + padded[i:i + 4]
                    feats[key] = feats.get(key, 0.0) + 0.2
        for first, second in zip(words, words[1:]):
            key = f"b:{first} {second}"
            feats[key] = feats.get(key, 0.0) + 0.6
        return feats

    def embed(self, texts: list[str], kind: str = "document") -> np.ndarray:  # noqa: ARG002
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for key, weight in self.features(text).items():
                h = zlib.crc32(key.encode("utf-8"))
                sign = 1.0 if (h >> 31) & 1 else -1.0
                out[row, h % self.dim] += sign * ((1.0 + math.log(weight)) if weight >= 1.0 else weight)
        return _normalise(out)

    def available(self) -> bool:
        return True


class OllamaEmbedder:
    kind = "neural"
    neural = True

    def __init__(self, base_url: str, model: str, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.name = f"ollama:{model}"
        self.timeout = timeout
        self.dim = 0

    def _prefix(self, kind: str) -> str:
        m = self.model.lower()
        if "nomic-embed" in m:
            return "search_query: " if kind == "query" else "search_document: "
        if "mxbai-embed" in m and kind == "query":
            return "Represent this sentence for searching relevant passages: "
        return ""

    def embed(self, texts: list[str], kind: str = "document") -> np.ndarray:
        import httpx

        payload = [self._prefix(kind) + (t or " ")[:8000] for t in texts]
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                resp = client.post(f"{self.base_url}/api/embed",
                                   json={"model": self.model, "input": payload, "truncate": True})
                if resp.status_code == 404 and "model" not in resp.text.lower():
                    vectors = []  # Ollama versions before /api/embed existed
                    for item in payload:
                        legacy = client.post(f"{self.base_url}/api/embeddings", json={"model": self.model, "prompt": item})
                        legacy.raise_for_status()
                        vectors.append(legacy.json()["embedding"])
                else:
                    resp.raise_for_status()
                    vectors = resp.json()["embeddings"]
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingUnavailable(f"Ollama embeddings unavailable ({type(exc).__name__}: {exc})") from exc
        arr = _normalise(np.asarray(vectors, dtype=np.float32))
        self.dim = int(arr.shape[1])
        return arr


class Model2VecEmbedder:
    kind = "neural"
    neural = True
    DEFAULT = "minishlab/potion-base-8M"

    def __init__(self, model: str = ""):
        self.model_name = model or self.DEFAULT
        self.name = f"model2vec:{self.model_name}"
        self.dim = 0
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                try:
                    from model2vec import StaticModel
                except ImportError as exc:  # pragma: no cover - optional dependency
                    raise EmbeddingUnavailable("model2vec is not installed (pip install synapse-os[embeddings])") from exc
                try:
                    self._model = StaticModel.from_pretrained(self.model_name)
                except Exception as exc:  # noqa: BLE001 - offline and not cached yet
                    raise EmbeddingUnavailable(f"model2vec model could not be loaded: {exc}") from exc
        return self._model

    def embed(self, texts: list[str], kind: str = "document") -> np.ndarray:  # noqa: ARG002
        model = self._load()
        arr = _normalise(np.asarray(model.encode([t or " " for t in texts]), dtype=np.float32))
        self.dim = int(arr.shape[1])
        return arr


class SentenceTransformersEmbedder:
    kind = "neural"
    neural = True

    def __init__(self, model: str = ""):
        self.model_name = model or "sentence-transformers/all-MiniLM-L6-v2"
        self.name = f"st:{self.model_name}"
        self.dim = 0
        self._model = None
        self._lock = threading.Lock()

    def embed(self, texts: list[str], kind: str = "document") -> np.ndarray:  # noqa: ARG002
        with self._lock:
            if self._model is None:
                try:
                    from sentence_transformers import SentenceTransformer

                    self._model = SentenceTransformer(self.model_name)
                except Exception as exc:  # noqa: BLE001
                    raise EmbeddingUnavailable(f"sentence-transformers unavailable: {exc}") from exc
        arr = _normalise(np.asarray(self._model.encode(texts, normalize_embeddings=True), dtype=np.float32))
        self.dim = int(arr.shape[1])
        return arr


def build_neural_embedder(config):
    """Pick the neural embedder the configuration asks for (or ``None`` for lexical-only search)."""
    pref = config.embeddings.provider
    ocfg = config.providers.ollama
    if pref == "hash":
        return None
    if pref in ("auto", "ollama") and ocfg.enabled and ocfg.embed_model:
        return OllamaEmbedder(ocfg.base_url, ocfg.embed_model)
    if pref == "ollama":
        log.warning("Embedding provider 'ollama' selected but no embed_model configured")
        return None
    if pref in ("auto", "model2vec") and importlib.util.find_spec("model2vec") is not None:
        return Model2VecEmbedder(config.embeddings.model if pref == "model2vec" else "")
    if pref == "sentence_transformers" and importlib.util.find_spec("sentence_transformers") is not None:
        return SentenceTransformersEmbedder(config.embeddings.model)
    return None
