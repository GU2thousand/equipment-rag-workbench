"""Parallel, scoped retrieval for an immutable document snapshot."""

import math
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, field
from threading import BoundedSemaphore
from time import monotonic
from typing import Protocol

from ..hybrid import RRF_CONSTANT, reciprocal_rank_fusion
from .models import Chunk, Document, Domain, Hit, Options, Plan, Retrieval
from .query import tokenize
from .selection import (
    child_only,
    facets,
    in_scope,
    order_hits,
    select_context,
    selection_limits,
)
from .vectors import (
    Embedder,
    LocalEmbedder,
    LocalVectorStore,
    VectorStore,
    unit_vectors,
)

Scores = list[tuple[str, float]]
Scopes = list[tuple[str, tuple[str, ...]]]
Rankings = list[list[Scores]]


class Ranker(Protocol):
    def rank(self, question: str, candidates: list[dict]) -> tuple[list[dict], dict | None]: ...


class LocalRanker:
    """Deterministic token-set F1 for offline comparisons."""

    model = "local-token-f1-v1"

    def __init__(self, domain: Domain):
        self.domain = domain

    def rank(self, question: str, candidates: list[dict]) -> tuple[list[dict], None]:
        question_terms = set(tokenize(question, self.domain))
        ranked = []
        for row in candidates:
            terms = set(tokenize(row["text"], self.domain))
            score = 2 * len(terms & question_terms) / max(1, len(terms) + len(question_terms))
            ranked.append({**row, "rerank_score": score})
        return sorted(ranked, key=lambda row: -row["rerank_score"]), None


def _rerank(ranker: Ranker, question: str, hits: tuple[Hit, ...]) -> tuple[tuple[Hit, ...], dict]:
    candidates = [{"chunk_id": h.chunk.chunk_id, "text": h.chunk.text} for h in hits]
    ranked, usage = ranker.rank(question, candidates)
    scores = {}
    for entry in ranked:
        key, score = entry["chunk_id"], entry["rerank_score"]
        if key in scores or type(score) not in (float, int) or not 0 <= score <= 1:
            raise ValueError("invalid ranker output")
        scores[key] = score
    if scores.keys() != {h.chunk.chunk_id for h in hits}:
        raise ValueError("ranker changed the candidate set")
    ordered = sorted(hits, key=lambda h: -scores[h.chunk.chunk_id])
    ranked_hits = tuple(h.model_copy(update={"rerank_score": scores[h.chunk.chunk_id]}) for h in ordered)
    counts = {k: v for k, v in (usage or {}).items()
              if k in {"input_tokens", "output_tokens", "total_tokens"} and type(v) is int and v >= 0}
    return ranked_hits, counts


# Timed-out native calls can keep running. A full lane cannot consume another lane's workers.
_POOLS = {
    name: (ThreadPoolExecutor(max_workers=8, thread_name_prefix=name), BoundedSemaphore(16))
    for name in ("dense", "bm25", "rerank")
}


@dataclass
class _Call:
    budget: int
    work: Callable
    start: float = field(default_factory=monotonic)
    elapsed: float = 0.0

    @property
    def deadline(self) -> float:
        return self.start + self.budget / 1000

    def __call__(self):
        try:
            if monotonic() >= self.deadline:
                raise TimeoutError
            return self.work(self.deadline)
        finally:
            self.elapsed = (monotonic() - self.start) * 1000


def _run(jobs: dict[str, tuple[int, Callable]], timings: dict, degraded: list) -> dict:
    pending = {}
    for name, (budget, work) in jobs.items():
        pool, capacity = _POOLS[name]
        if not capacity.acquire(blocking=False):
            degraded.append(f"{name.upper()}_BUSY")
            continue
        call = _Call(budget, work)
        try:
            future = pool.submit(call)
        except RuntimeError:
            capacity.release()
            degraded.append(f"{name.upper()}_FAILED")
            continue
        future.add_done_callback(lambda _, slot=capacity: slot.release())
        pending[name] = (future, call)
    completed = {}
    for name, (future, call) in pending.items():
        try:
            error = future.exception(timeout=max(0, call.deadline - monotonic()))
            if call.elapsed > call.budget:
                raise TimeoutError
        except TimeoutError:
            timings[name] = call.budget
            degraded.append(f"{name.upper()}_TIMEOUT")
            continue
        timings[name] = call.elapsed
        if isinstance(error, TimeoutError):
            degraded.append(f"{name.upper()}_TIMEOUT")
        elif isinstance(error, Exception):
            degraded.append(f"{name.upper()}_FAILED")
        else:
            completed[name] = future.result()
    return completed


class _BM25:
    def __init__(self, chunks: tuple[Chunk, ...], previous=None, unchanged: frozenset[str] = frozenset()):
        self.postings = defaultdict(dict)
        self.lengths = {}
        self.body = {}
        if previous is not None:
            self.lengths = {key: previous.lengths[key] for key in unchanged}
            self.body = {key: previous.body[key] for key in unchanged}
            for term, counts in previous.postings.items():
                kept = {key: n for key, n in counts.items() if key in unchanged}
                if kept:
                    self.postings[term] = kept
        for chunk in chunks:
            if chunk.chunk_id in unchanged:
                continue
            terms = tokenize(chunk.search_text or chunk.text, chunk.document.domain)
            self.body[chunk.chunk_id] = frozenset(
                tokenize(chunk.text, chunk.document.domain)
                if chunk.search_text and chunk.search_text != chunk.text else terms
            )
            self.lengths[chunk.chunk_id] = len(terms)
            for term, count in Counter(terms).items():
                self.postings[term][chunk.chunk_id] = count

    def search(self, terms: set[str], ids: tuple[str, ...], top_k: int) -> Scores:
        # Document frequency and average length must reflect this access scope too.
        allowed = set(ids)
        avg = sum(self.lengths[key] for key in ids) / len(ids) or 1
        scores = defaultdict(float)
        k1, b = 1.2, 0.75
        for term in sorted(terms):
            posting = self.postings.get(term, {})
            matching = allowed.intersection(posting)
            if not matching:
                continue
            idf = math.log1p((len(ids) - len(matching) + 0.5) / (len(matching) + 0.5))
            for key in matching:
                count = posting[key]
                norm = k1 * (1 - b + b * self.lengths[key] / avg)
                scores[key] += idf * count * (k1 + 1) / (count + norm)
        return sorted(scores.items(), key=lambda row: (-row[1], row[0]))[:top_k]


def _merge(variants: list[Scores], top_k: int) -> Scores:
    if len(variants) == 1:
        return variants[0]
    scores = defaultdict(float)
    for rows in variants:
        for rank, (key, _) in enumerate(rows, 1):
            scores[key] += 1 / (RRF_CONSTANT + rank)
    return sorted(scores.items(), key=lambda row: (-row[1], row[0]))[:top_k]


def _trace(hits: tuple[Hit, ...], *, reranked: bool = False) -> list[dict]:
    return [
        {"chunk_id": h.chunk.chunk_id, "document_id": h.chunk.document.document_id,
         "rank": i, "score": h.rerank_score if reranked else h.score, "lanes": h.lanes}
        for i, h in enumerate(hits, 1)
    ]


class SearchIndex:
    def __init__(
        self, chunks: tuple[Chunk, ...], *, embedder: Embedder | None = None,
        vector_store: VectorStore | None = None,
    ):
        self._embedder = embedder if embedder is not None else LocalEmbedder()
        self._store = vector_store if vector_store is not None else LocalVectorStore()
        self._profile = self._model_identity()
        self._chunks = self._bind(chunks)
        self._bm25 = _BM25(chunks)
        vectors = unit_vectors(self._embedder, [c.search_text or c.text for c in chunks])
        self._store.build(chunks, vectors)

    def _model_identity(self):
        return getattr(self._embedder, "model", None), getattr(self._embedder, "dimension", None)

    @staticmethod
    def _bind(chunks: tuple[Chunk, ...]) -> dict[str, Chunk]:
        bound = {c.chunk_id: child_only(c) for c in chunks}
        if len(bound) != len(chunks):
            raise ValueError("duplicate chunk IDs")
        return bound

    def refresh(self, chunks: tuple[Chunk, ...]) -> "SearchIndex":
        if type(self._store) is not LocalVectorStore:
            raise ValueError("incremental refresh requires a local vector store")
        if self._model_identity() != self._profile:
            raise ValueError("embedding model changed")
        updated = copy(self)
        updated._chunks = self._bind(chunks)
        unchanged = {
            c.chunk_id for c in chunks
            if (old := self._chunks.get(c.chunk_id)) and (old.search_text or old.text) == (c.search_text or c.text)
        }
        vectors = self._store.refreshed_vectors(self._embedder, chunks, unchanged)
        updated._store = LocalVectorStore()
        updated._store.build(chunks, vectors)
        lexical = frozenset(
            k for k in unchanged if self._chunks[k].text == updated._chunks[k].text
            and self._chunks[k].document.domain == updated._chunks[k].document.domain
        )
        updated._bm25 = _BM25(chunks, self._bm25, lexical)
        return updated

    def _scopes(self, ids: tuple[str, ...], plan: Plan, options: Options) -> Scopes:
        scopes = [("global", ids)]
        if options.selection not in {"priority", "coverage"}:
            return scopes
        preferred = tuple(k for k in ids if self._chunks[k].document.document_id in plan.sources)
        used = {ids}
        if preferred and preferred != ids:
            scopes.append(("preferred", preferred))
            used.add(preferred)
        groups = defaultdict(list)
        for key in preferred or ids:
            for facet in sorted(facets(self._chunks[key], plan, self._bm25.body[key])):
                if facet.kind == "model" or options.selection == "coverage":
                    groups[facet].append(key)
        for facet, keys in groups.items():
            group = tuple(keys)
            if group not in used:
                scopes.append((facet.kind, group))
                used.add(group)
        return scopes

    def _dense(self, variants, scopes: Scopes, top_k, deadline) -> Rankings:
        if self._model_identity() != self._profile:
            raise ValueError("embedding model changed")
        vectors = unit_vectors(self._embedder, list(variants))
        rankings = []
        for _, ids in scopes:
            allowed = set(ids)
            group = []
            for vector in vectors:
                remaining = math.ceil((deadline - monotonic()) * 1000)
                if remaining <= 0:
                    raise TimeoutError
                rows = self._store.search(vector, ids, top_k, remaining)
                seen = set()
                for key, score in rows:
                    if (key not in allowed or key in seen or type(score) not in (float, int)
                            or not -1.00001 <= score <= 1.00001):
                        raise ValueError("invalid vector search results")
                    seen.add(key)
                group.append(sorted(rows, key=lambda row: (-row[1], row[0]))[:top_k])
            rankings.append(group)
        return rankings

    def _lexical(self, variants, domain, scopes: Scopes, top_k, deadline) -> Rankings:
        queries = [set(tokenize(variant, domain)) for variant in variants]
        rankings = []
        for kind, ids in scopes:
            if monotonic() >= deadline:
                raise TimeoutError
            group = []
            for terms in queries:
                rows = self._bm25.search(terms, ids, top_k)
                if not rows and kind != "global":
                    rows = [(key, 0.0) for key in sorted(ids)[:top_k]]
                group.append(rows)
            rankings.append(group)
        return rankings

    def _fuse(self, runs: dict[str, list[Scores]], options: Options) -> tuple[tuple[Hit, ...], dict]:
        def rows(scores):
            return [
                {"chunk_id": k, "document_id": self._chunks[k].document.document_id, "rank": i, "score": s}
                for i, (k, s) in enumerate(scores, 1)
            ]

        trace = {"dense": [], "bm25": []}
        for name, variants in runs.items():
            trace[name] = rows(_merge(variants, options.top_k))
        trace["variants"] = [
            {name: rows(variants[i]) for name, variants in runs.items()}
            for i in range(len(next(iter(runs.values()))))
        ]
        if options.mode == "hybrid":
            merged = reciprocal_rank_fusion(trace["dense"], trace["bm25"], options.top_k * 2)
        else:
            merged = [
                {**r, "lanes": {options.mode: {"rank": r["rank"], "score": r["score"]}}}
                for r in trace[options.mode]
            ]
        hits = tuple(Hit(chunk=self._chunks[r["chunk_id"]], score=r["score"], lanes=r["lanes"]) for r in merged)
        trace["rrf"] = _trace(hits)
        return hits, trace

    def search(
        self, plan: Plan, allowed: tuple[Document, ...], options: Options, *, ranker: Ranker | None = None,
    ) -> Retrieval:
        timings = dict.fromkeys(("dense", "bm25", "rrf", "rerank", "context"), 0.0)
        trace = {key: [] for key in ("dense", "bm25", "fused", "reranked", "scoped", "excluded")}
        permitted = {d.document_id: d for d in allowed}
        chunks = tuple(
            c for c in self._chunks.values()
            if permitted.get(c.document.document_id) == c.document and in_scope(c, plan.query)
        )
        variants = tuple(dict.fromkeys(v for v in plan.variants if v.strip()))
        if not chunks or not variants or plan.clarify or plan.entities.get("unmatched_source"):
            return Retrieval(trace=trace, timings_ms=timings)
        scopes = self._scopes(tuple(c.chunk_id for c in chunks), plan, options)
        jobs = {}
        if options.mode != "bm25":
            jobs["dense"] = (options.dense_ms, lambda end: self._dense(variants, scopes, options.top_k, end))
        if options.mode != "dense":
            jobs["bm25"] = (options.bm25_ms, lambda end: self._lexical(
                variants, plan.query.domain, scopes, options.top_k, end,
            ))
        degraded = []
        runs = _run(jobs, timings, degraded)
        if not runs:
            return Retrieval(error="RETRIEVAL_FAILED", trace=trace, timings_ms=timings, degraded=tuple(degraded))

        started = monotonic()
        pool = {}
        for i, (kind, _) in enumerate(scopes):
            hits, history = self._fuse({name: results[i] for name, results in runs.items()}, options)
            if i == 0:
                trace.update(history)
            else:
                trace["scoped"].append({"kind": kind, **history})
            for hit in hits:
                pool.setdefault(hit.chunk.chunk_id, hit)
        labels = {key: facets(hit.chunk, plan, self._bm25.body[key]) for key, hit in pool.items()}
        ordered, _ = order_hits(tuple(pool.values()), plan, options, labels)
        candidates = ordered[:options.top_k]
        trace["fused"] = _trace(candidates)
        trace["excluded"].extend({"chunk_id": h.chunk.chunk_id, "reason": "top_k"} for h in ordered[options.top_k:])
        timings["rrf"] = (monotonic() - started) * 1000

        if options.rerank and candidates:
            provider = ranker if ranker is not None else LocalRanker(plan.query.domain)
            trace["ranker"] = getattr(provider, "model", None)
            if trace["ranker"] not in (LocalRanker.model, "gte-rerank-v2"):
                trace["ranker"] = "custom"
            before = candidates
            jobs = {"rerank": (options.rerank_ms, lambda _: _rerank(provider, plan.query.question, before))}
            result = _run(jobs, timings, degraded)
            if "rerank" in result:
                candidates, trace["rerank_usage"] = result["rerank"]
                trace["reranked"] = _trace(candidates, reranked=True)
        started = monotonic()
        context, excluded = select_context(candidates, plan, options, chunks=chunks)
        trace["excluded"].extend(excluded)
        limit, adaptive = selection_limits(candidates, options)
        trace["selection"] = {
            "strategy": options.selection, "limit": limit, "adaptive_k": adaptive,
            "selected_k": len(context), "threshold": options.threshold,
        }
        timings["context"] = (monotonic() - started) * 1000
        return Retrieval(
            candidates=candidates, context=context, trace=trace,
            timings_ms=timings, degraded=tuple(degraded),
        )
