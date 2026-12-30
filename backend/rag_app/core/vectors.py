"""Offline lexical vectors and the injection points for embedding and index providers."""

import re
from typing import Protocol
from unicodedata import normalize
from zlib import crc32

import numpy as np

from .models import Chunk

DIMENSION = 1024
_TOKEN = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*|[^\W_]")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]] | np.ndarray: ...


class VectorStore(Protocol):
    def build(self, chunks: tuple[Chunk, ...], vectors: np.ndarray) -> None: ...

    def search(
        self, vector: np.ndarray, allowed_ids: tuple[str, ...], top_k: int, timeout_ms: int
    ) -> list[tuple[str, float]]: ...


class LocalEmbedder:
    """Signed feature hashing of character and identifier n-grams. No trained model."""

    model = "local-hash-ngram-v1"
    dimension = DIMENSION

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = np.zeros((len(texts), DIMENSION), dtype=np.float32)
        for row, text in zip(vectors, texts, strict=True):
            terms = _TOKEN.findall(normalize("NFKC", text).casefold()) or [text]
            for size, weight in ((1, 0.6), (2, 1.0), (3, 0.8)):
                for i in range(len(terms) - size + 1):
                    code = crc32(" ".join(terms[i:i + size]).encode())
                    row[code % DIMENSION] += weight if code & (1 << 31) else -weight
        return vectors


def unit_vectors(embedder: Embedder, texts: list[str]) -> np.ndarray:
    if not texts:
        return np.empty((0, DIMENSION), dtype=np.float32)
    raw = np.asarray(embedder.embed(texts))
    if raw.shape != (len(texts), DIMENSION) or raw.dtype.kind not in "fiu":
        raise ValueError("invalid embedding dimensions or data type")
    vectors = raw.astype(np.float32, copy=False)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("invalid embedding norm")
    return vectors / norms


class LocalVectorStore:
    """Exact cosine similarity over the authorized rows only."""

    def build(self, chunks: tuple[Chunk, ...], vectors: np.ndarray) -> None:
        self._offsets = {chunk.chunk_id: i for i, chunk in enumerate(chunks)}
        self._vectors = vectors

    def refreshed_vectors(
        self, embedder: Embedder, chunks: tuple[Chunk, ...], unchanged: set[str],
    ) -> np.ndarray:
        """Copy retained rows in the new order without keeping the old matrix alive."""
        matrix = np.empty((len(chunks), DIMENSION), dtype=np.float32)
        changed = []
        for i, chunk in enumerate(chunks):
            if chunk.chunk_id in unchanged:
                matrix[i] = self._vectors[self._offsets[chunk.chunk_id]]
            else:
                changed.append(i)
        if changed:
            matrix[changed] = unit_vectors(embedder, [chunks[i].search_text or chunks[i].text for i in changed])
        return matrix

    def search(
        self, vector: np.ndarray, allowed_ids: tuple[str, ...], top_k: int, timeout_ms: int
    ) -> list[tuple[str, float]]:
        if not allowed_ids:
            return []
        rows = self._vectors[[self._offsets[key] for key in allowed_ids]]
        scores = rows @ vector
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], allowed_ids[i]))
        return [(allowed_ids[i], float(scores[i])) for i in order[:top_k]]
