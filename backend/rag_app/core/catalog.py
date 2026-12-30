"""Immutable search snapshots. Writers install a complete replacement before readers use it."""

import json
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from threading import RLock
from time import monotonic

from .answer import verify_answer
from .cache import CivicCache, restore_result
from .calculations import Calendar
from .eligibility import can_publish, eligible, publish, visible
from .models import (
    Chunk,
    Document,
    Options,
    Parsed,
    Plan,
    Principal,
    Query,
    Result,
    Retrieval,
)
from .pipeline import Workbench, _scope
from .postgres import PostgresStore
from .query import understand

_MODEL = "local-hash-ngram-v1:local-token-f1-v1:extractive-v1:prompt-v1"
_REQUIRED = {
    "document_family_id",
    "document_number",
    "document_version",
    "title",
    "region",
    "service_item",
    "applicable_object",
    "effective_from",
    "domain",
}
_OPTIONAL = {"document_id", "supersedes", "effective_to", "visibility", "roles", "departments", "aliases"}


def submission(metadata: str, filename: str, data: bytes, actor: Principal) -> Document:
    values = json.loads(metadata)
    if not isinstance(values, dict) or _REQUIRED - values.keys() or values.keys() - _REQUIRED - _OPTIONAL:
        raise ValueError("unexpected document fields")
    for key, value in values.items():
        if key in {"roles", "departments", "aliases"}:
            if not isinstance(value, list) or len(value) > 32:
                raise ValueError("invalid document list")
            fields = value
        elif key in _OPTIONAL and value is None:
            continue
        else:
            fields = [value]
        if any(not isinstance(s, str) or len(s) > 256 or s.strip() != s or "\0" in s for s in fields):
            raise ValueError("invalid document field")
    if any(not values[key] for key in _REQUIRED - {"region", "service_item", "applicable_object"}):
        raise ValueError("missing document metadata")
    if values["domain"] == "civic" and not all(values[k] for k in ("region", "service_item", "applicable_object")):
        raise ValueError("missing scope")
    if not filename or len(filename) > 255:
        raise ValueError("invalid filename")
    if "document_id" not in values:
        identity = [values[k] for k in ("domain", "document_family_id", "document_number", "document_version")]
        values["document_id"] = "upload-" + sha256(json.dumps(identity).encode()).hexdigest()[:32]
    if values.setdefault("visibility", "restricted") == "restricted":
        values.setdefault("roles", ["staff"])
        values.setdefault("departments", ["便民中心"])
        if not values["roles"] or not values["departments"]:
            raise PermissionError
    doc = Document(**values, source_hash=sha256(data).hexdigest(), filename=filename)
    if (
        not can_publish(doc, actor)
        or set(doc.departments) - set(actor.departments)
        or set(doc.roles) - set(actor.roles)
    ):
        raise PermissionError
    return doc


def pending(item: Parsed) -> bool:
    return item.needs_review or item.document.status == "PENDING_REVIEW"


def _review_status(item: Parsed) -> Parsed:
    if item.needs_review and item.document.status != "PENDING_REVIEW":
        doc = item.document.model_copy(update={"status": "PENDING_REVIEW"})
        return item.model_copy(update={"document": doc})
    return item


def _identity(doc: Document):
    return doc.domain, doc.document_family_id, doc.document_number, doc.document_version


@dataclass(frozen=True)
class Snapshot:
    revision: str
    rows: dict[str, Parsed]
    bench: Workbench
    chunks: dict[str, Chunk]

    @classmethod
    def build(cls, revision: str, rows: tuple[Parsed, ...], bench: Workbench) -> "Snapshot":
        if not revision:
            digest = sha256()
            for row in rows:
                digest.update(row.model_dump_json().encode())
            revision = digest.hexdigest()
        chunks = {c.chunk_id: c.model_copy(update={"parent_text": ""}) if c.parent_text else c for c in bench.chunks}
        return cls(revision, {p.document.document_id: p for p in rows}, bench, chunks)

    def checked_hit(self, payload: dict, query: Query, actor: Principal, day: date, calendar: Calendar | None):
        hit = restore_result(payload)
        docs = tuple(d for d in self.bench.documents if d.domain == query.domain and visible(d, actor))
        plan = understand(query, docs, self.bench.options, today=day)
        allowed, _ = _scope(docs, plan, day, self.bench.options, self.bench._same_content)
        if not allowed or plan.query != hit.plan.query:
            return None
        for evidence in hit.retrieval.context:
            for chunk in (evidence.chunk, *evidence.members):
                if chunk.document not in allowed or self.chunks.get(chunk.chunk_id) != chunk:
                    return None
        checked = verify_answer(hit.answer, plan, hit.retrieval.context, allowed, today=day, calendar=calendar)
        if not checked.verified:
            return None
        return hit.model_copy(
            update={
                "plan": plan,
                "answer": checked,
                "retrieval": Retrieval(context=hit.retrieval.context),
            }
        )


class Catalog:
    def __init__(
        self,
        parsed: tuple[Parsed, ...],
        originals: dict[str, bytes] | None,
        store: PostgresStore | None,
        cache: CivicCache | None,
        options: Options,
        today: date | None,
        calendar: Calendar | None,
        **providers,
    ):
        if not options.verify or not options.version_filter:
            raise ValueError("the API requires citation and version checks")
        self._writer = RLock()
        self.store = store
        self.cache = cache
        self.calendar = calendar
        self._originals = dict(originals or {})
        self._cache_answers = (
            cache is not None and not callable(calendar) and all(v is None for v in providers.values())
        )
        self._model = _MODEL
        if calendar and not callable(calendar):
            dates = sorted((d.isoformat(), value) for d, value in calendar.items())
            self._model += ":" + sha256(json.dumps(dates).encode()).hexdigest()
        revision, parsed = store.load_snapshot() if store else ("", tuple(map(_review_status, parsed)))
        bench = Workbench(parsed, options=options, today=today, calendar=calendar, **providers)
        self._view = Snapshot.build(revision, parsed, bench)

    def current(self) -> Snapshot:
        view = self._view
        if self.store is None or self.store.revision() == view.revision:
            return view
        with self._writer:
            if self._view is view:
                revision, rows = self.store.load_snapshot()
                self._view = Snapshot.build(revision, rows, view.bench.refresh(rows))
            return self._view

    def original(self, doc: Document, actor: Principal) -> bytes | None:
        if not visible(doc, actor):
            return None
        if self.store:
            data = self.store.original(doc.document_id, actor)
        else:
            data = self._originals.get(doc.source_hash, self._originals.get(doc.document_id))
        return data if data and sha256(data).hexdigest() == doc.source_hash else None

    def _save_memory(self, item: Parsed, data: bytes, actor: Principal, review: bool) -> bool:
        before = self._view
        doc = item.document
        docs = tuple(p.document for p in before.rows.values())
        for prior in docs:
            linked = prior.document_id in (doc.document_id, doc.supersedes) or _identity(prior) == _identity(doc)
            if linked and not can_publish(prior, actor):
                raise PermissionError
        target = before.rows.get(doc.document_id)
        if review and (not target or not pending(target) or pending(item)):
            raise ValueError("review target changed")
        if not review and target and pending(target):
            doc = doc.model_copy(update={"status": "PENDING_REVIEW"})
        updated = publish(docs, doc)
        if updated == docs:
            return False
        records = {**before.rows, doc.document_id: item}
        rows = tuple(records[d.document_id].model_copy(update={"document": d}) for d in updated)
        refreshed = Snapshot.build("", rows, before.bench.refresh(rows))
        self._originals[doc.source_hash] = data
        self._view = refreshed
        return True

    def save(self, item: Parsed, data: bytes, actor: Principal, *, review: bool = False) -> tuple[Parsed, bool]:
        item = _review_status(item)
        doc = item.document
        if not can_publish(doc, actor):
            raise PermissionError
        with self._writer:
            if self.store:
                changed = self.store.save(item, data, actor, review=review)
            else:
                changed = self._save_memory(item, data, actor, review)
            view = self.current()
            result = next((row for row in view.rows.values() if _identity(row.document) == _identity(doc)), None)
            if not result or not can_publish(result.document, actor) or result.document.source_hash != doc.source_hash:
                raise PermissionError
            if changed and self.cache:
                self.cache.invalidate()
            return result, not changed

    def documents(self, view: Snapshot, actor: Principal, query: Query, version: str) -> list[Document]:
        day = query.as_of
        docs = tuple(d for d in view.bench.documents if d.domain == query.domain and visible(d, actor))
        if version != "all":
            unfiltered = Query(question="", domain=query.domain)
            plan = Plan(query=unfiltered, normalized="", variants=("",))
            current = eligible(docs, actor, plan, day)
            if version == "current":
                docs = current
            else:
                active = {d.document_id for d in current}
                docs = tuple(
                    d for d in docs if d.document_id not in active and d.effective_from and d.effective_from <= day
                )
        scoped = {d.document_id: d for d in docs if not query.region or d.region == query.region}
        key = {
            "kind": "query",
            "version": f"{view.revision}:{day}:{version}",
            "model": self._model,
            "options": view.bench.options,
        }
        needle = query.question.casefold()

        def matches(doc: Document) -> bool:
            names = (doc.title, doc.service_item, doc.document_number, *doc.aliases)
            return any(needle in text.casefold() for text in names)

        if self.cache:
            cached = self.cache.get(query, actor, **key)
            if cached and all(k in scoped and matches(scoped[k]) for k in cached["document_ids"]):
                return [scoped[k] for k in cached["document_ids"]]
        found = [doc for doc in scoped.values() if matches(doc)]
        if self.cache and len(found) <= 512:
            self.cache.put(query, actor, {"document_ids": [d.document_id for d in found]}, **key)
        return found

    def ask(self, view: Snapshot, query: Query, actor: Principal, day: date) -> Result:
        if not self._cache_answers:
            return view.bench.ask(query, actor)
        key = {"version": f"{view.revision}:{day}", "model": self._model, "options": view.bench.options}
        start = monotonic()
        payload, failed = self.cache.read(query, actor, **key)
        if payload:
            try:
                hit = view.checked_hit(payload, query, actor, day, self.calendar)
            except (ValueError, TypeError, KeyError):
                hit = None
            if hit:
                return hit.model_copy(update={"timings_ms": {"cache_read": (monotonic() - start) * 1000}})
        elapsed = (monotonic() - start) * 1000
        result = view.bench.ask(query, actor)
        retrieval = result.retrieval
        if failed:
            degraded = (*retrieval.degraded, "REDIS_UNAVAILABLE")
            retrieval = retrieval.model_copy(update={"degraded": degraded})
        elif result.answer.verified and not result.retrieval.degraded:
            self.cache.put(query, actor, result.model_dump(mode="json"), **key)
        return result.model_copy(
            update={
                "retrieval": retrieval,
                "timings_ms": {**result.timings_ms, "cache_read": elapsed},
                "cache_status": "unavailable" if failed else "miss",
            }
        )
