"""One immutable document snapshot, with a fresh authorization scope per request."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from copy import copy
from datetime import date
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4

from .answer import SemanticVerifier, generate
from .calculations import Calendar
from .chunking import chunks
from .eligibility import resolve_visible, visible
from .models import (
    Answer,
    Chunk,
    Document,
    Options,
    Parsed,
    Plan,
    Principal,
    Query,
    Result,
)
from .query import understand
from .retrieval import Ranker, SearchIndex
from .vectors import Embedder, VectorStore

_WORKERS = 16
_GENERATION_POOL = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="rag-generation")
_GENERATION_SLOTS = BoundedSemaphore(_WORKERS)
_DEFAULT_OPTIONS = Options()
_ANONYMOUS = Principal()
_Generation = tuple[Answer, dict[str, float]]


def _ms(start: float) -> float:
    return (monotonic() - start) * 1000


def _scope(
    catalog: tuple[Document, ...], plan: Plan, day: date, options: Options,
    same_content: Callable[[Document, Document], bool],
) -> tuple[tuple[Document, ...], str | None]:
    query = plan.query
    if plan.clarify or plan.entities.get("unmatched_source") or not query.question.strip():
        return (), None
    infer_region = options.understand and query.domain == "civic" and not (query.document_ids or plan.sources)
    if infer_region and not (query.service_item or plan.entities.get("service_item")):
        return (), None
    allowed, reason = resolve_visible(
        catalog, plan, query.compare_dates or (query.as_of or day,),
        same_content=same_content if infer_region else None,
    )
    if reason:
        return (), reason
    if set(query.document_ids).difference(d.document_id for d in allowed):
        return (), None
    if plan.sources:
        ids = set(plan.sources)
        named = tuple(d for d in allowed if d.document_id in ids)
        available = {
            "document_id": {d.document_id for d in named},
            "document_number": {d.document_number for d in named},
            "document_name": {name for d in named for name in (d.title, d.filename)},
            "document_alias": {alias for d in named for alias in d.aliases},
        }
        if not named or any(not values.issuperset(plan.entities.get(key, ())) for key, values in available.items()):
            return (), None
    return allowed, None


def _bounded_generate(work: Callable[[], _Generation], budget_ms: int) -> _Generation:
    start = monotonic()
    if not _GENERATION_SLOTS.acquire(blocking=False):
        return Answer(status="system_error", reason_code="GENERATION_BUSY", answer="生成服务繁忙，请稍后重试。"), {}
    try:
        future = _GENERATION_POOL.submit(work)
    except RuntimeError:
        _GENERATION_SLOTS.release()
        raise
    future.add_done_callback(lambda _: _GENERATION_SLOTS.release())
    done, _ = wait((future,), timeout=max(0, (budget_ms - _ms(start)) / 1000))
    if not done or _ms(start) > budget_ms:
        future.cancel()
        return Answer(status="system_error", reason_code="GENERATION_TIMEOUT", answer="生成超时，请稍后重试。"), {}
    return future.result()


class Workbench:
    def __init__(
        self, parsed: tuple[Parsed, ...], *, options: Options = _DEFAULT_OPTIONS, today: date | None = None,
        calendar: Calendar | None = None, embedder: Embedder | None = None,
        vector_store: VectorStore | None = None, ranker: Ranker | None = None, generator=None,
        verifier: SemanticVerifier | None = None,
        rewriter: Callable[[str], str] | None = None,
    ):
        self.options = options
        self.today = today
        self._versions: dict[str, tuple[str, ...]] = {}
        self._parts: dict[str, tuple[Parsed, tuple[Chunk, ...]]] = {}
        self._load(parsed)
        self.index = SearchIndex(self.chunks, embedder=embedder, vector_store=vector_store)
        self._calendar = calendar
        self._ranker = ranker
        self._generator = generator
        self._verifier = verifier
        self._rewriter = rewriter

    def _load(self, parsed: tuple[Parsed, ...]) -> None:
        versions = {}
        parts = {}
        for source in parsed:
            doc = source.document
            key = doc.document_id
            if key in versions:
                raise ValueError("duplicate document IDs")
            versions[key] = (
                doc.domain, doc.document_family_id, doc.document_number, doc.document_version, doc.source_hash,
            )
            if source.needs_review or doc.status == "PENDING_REVIEW":
                continue
            prior = self._parts.get(key)
            if prior and prior[0] == source:
                parts[key] = prior
                continue
            if len({b.block_id for b in source.blocks}) != len(source.blocks):
                raise ValueError("duplicate block IDs in one document")
            parts[key] = source, chunks(source, self.options.strategy)
        if self._versions.items() - versions.items():
            raise ValueError("refresh must retain all prior document versions")
        self._versions = versions
        self._parts = parts
        self.documents = tuple(p.document for p, _ in parts.values())
        self.chunks = tuple(chunk for _, group in parts.values() for chunk in group)

    def refresh(self, parsed: tuple[Parsed, ...]) -> "Workbench":
        """Prepare a new local index from the full published catalog without mutating in-flight reads."""
        updated = copy(self)
        updated._load(parsed)
        updated.index = self.index.refresh(updated.chunks)
        return updated

    def _same_content(self, city: Document, district: Document) -> bool:
        def content(doc: Document):
            parsed, _ = self._parts[doc.document_id]
            return tuple(
                (b.kind, b.original_text, b.heading_path, b.section_path, b.table_title,
                 b.headers, b.cells, b.units, b.footnotes)
                for b in parsed.blocks
            )

        return content(city) == content(district)

    def ask(self, query: Query, principal: Principal = _ANONYMOUS) -> Result:
        started = monotonic()
        day = self.today or date.today()
        catalog = tuple(d for d in self.documents if d.domain == query.domain and visible(d, principal))
        plan = understand(query, catalog, self.options, rewriter=self._rewriter, today=day)
        timings = {"query": _ms(started)}

        start = monotonic()
        allowed, reason = _scope(catalog, plan, day, self.options, self._same_content)
        if reason == "MISSING_REGION":
            plan = plan.model_copy(update={
                "query": plan.query.model_copy(update={"region": ""}),
                "clarify": reason, "intents": (*plan.intents, "clarify"),
            })
        timings["eligibility"] = _ms(start)
        start = monotonic()
        retrieval = self.index.search(plan, allowed, self.options, ranker=self._ranker)
        timings.update(retrieval.timings_ms)
        timings["retrieval"] = _ms(start)

        if retrieval.error:
            answer = Answer(status="system_error", reason_code=retrieval.error, answer="检索失败，请稍后重试。")
        else:
            start = monotonic()

            def respond() -> _Generation:
                stages: dict[str, float] = {}
                result = generate(
                    plan, retrieval.context, allowed, self.options.model_copy(update={"version_filter": True}),
                    today=day, disposition=reason, calendar=self._calendar, generator=self._generator,
                    verifier=self._verifier, timings_ms=stages,
                )
                return result, stages

            answer, stages = _bounded_generate(respond, self.options.generation_ms) if retrieval.context else respond()
            timings.update(stages)
            timings["generation_total"] = _ms(start)
            if answer.verified:
                timings["first_verified"] = _ms(started)

        return Result(
            request_id=uuid4().hex, trace_id=uuid4().hex, run_id=uuid4().hex,
            plan=plan, retrieval=retrieval, answer=answer, timings_ms={**timings, "total": _ms(started)},
        )
