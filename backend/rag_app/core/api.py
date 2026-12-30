"""CivicKB's isolated, same-origin HTTP interface."""

import json
import logging
import re
from datetime import date
from hashlib import sha256
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg import Error as DatabaseError
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders, UploadFile

from .answer import SemanticVerifier
from .cache import CivicCache
from .calculations import Calendar
from .catalog import Catalog, Snapshot, pending, submission
from .eligibility import can_publish, valid_on, visible
from .graphql_api import execute_query
from .models import Document, Domain, Options, Parsed, Principal, Query, Result
from .parsing import VisionProvider, parse_document
from .postgres import PostgresStore
from .telemetry import Traces, elapsed

_MAX_FILE = 5 * 1024 * 1024
_TOKEN = re.compile(r"[a-zA-Z0-9._~+/-]+=*")
_ANONYMOUS = Principal()
_DEFAULTS = Options()
_FAILURES = (DatabaseError, OSError, RuntimeError, ValueError, TypeError, LookupError, ArithmeticError)
_INVALID = "请求参数无效。"
_MISSING = "未找到该记录。"
_UNAVAILABLE = "服务暂时不可用，请稍后重试。"
_DENIED = "没有发布权限。"
_LOG = logging.getLogger(__name__)


class _Boundary:
    """Authenticate and limit bytes before FastAPI decodes JSON or spools an upload."""

    def __init__(self, app, users: dict[bytes, Principal], store: PostgresStore | None):
        self.app = app
        self.users = users
        self.store = store

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        state = request.state
        state.started = monotonic()
        state.request_id = uuid4().hex
        state.actor = _ANONYMOUS
        limit = _MAX_FILE + 32768 if scope["path"] == "/v1/documents" else 512 * 1024
        received = 0
        status = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "请求过大。")
            return message

        async def private_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["Vary"] = "Authorization"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Request-ID"] = state.request_id
            await send(message)

        try:
            credentials = request.headers.getlist("authorization")
            if credentials:
                scheme, _, key = credentials[0].partition(" ")
                actor = self.users.get(sha256(key.encode()).digest())
                if len(credentials) != 1 or scheme.lower() != "bearer" or actor is None:
                    return await JSONResponse(
                        {"detail": "身份凭证无效。"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
                    )(scope, receive, private_send)
                state.actor = actor
            await self.app(scope, limited_receive, private_send)
        except _FAILURES:
            _LOG.error("request_failed", extra={"request_id": state.request_id})
            if not status:
                await JSONResponse({"detail": _UNAVAILABLE}, status_code=503)(scope, receive, private_send)
        finally:
            action = "denied" if status in (401, 403, 404) else getattr(state, "action", None)
            if self.store and action:
                try:
                    await run_in_threadpool(
                        self.store.audit,
                        state.actor,
                        state.request_id,
                        action,
                        {"duration_ms": elapsed(state.started), "status_code": status},
                    )
                except (DatabaseError, OSError, RuntimeError):
                    _LOG.error("audit_failed", extra={"request_id": state.request_id})


def _nonempty(query: Query) -> Query:
    if not query.question.strip():
        raise ValueError("empty question")
    return query


_Question = Annotated[Query, AfterValidator(_nonempty)]


class _GraphRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(max_length=8192)
    variables: dict | None = None


class _Stage(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    stage: Literal["S0", "S1", "S2", "S3", "S4"]
    passed: int = Field(ge=0)
    total: int = Field(ge=0)
    pending: int = Field(ge=0)
    errors: int = Field(ge=0)
    recall5: float | None = Field(default=None, ge=0, le=1)
    mrr5: float | None = Field(default=None, ge=0, le=1)
    p95_ms: float | None = Field(default=None, ge=0)


class EvaluationSummary(BaseModel):
    mode: Literal["unavailable", "offline-synthetic-dev", "offline-synthetic-test"] = "unavailable"
    stages: list[_Stage] = Field(default_factory=list, max_length=5)


def _publisher(actor: Principal) -> bool:
    return actor.user_id != "anonymous" and bool({"publisher", "admin"}.intersection(actor.roles))


def _public_document(doc: Document) -> dict:
    return doc.model_dump(mode="json", exclude={"roles", "departments", "owner"})


def _dto(view: Snapshot, result: Result, request_id: str) -> dict:
    answer = result.answer
    if answer.status == "answered" and not answer.verified:
        raise ValueError("unchecked answer")
    citations = []
    for claim in answer.claims:
        chunk = view.chunks[claim.chunk_id]
        citations.append(
            {
                "citation_id": claim.citation_id,
                "document_id": claim.document_id,
                "title": chunk.document.title,
                "document_number": claim.document_number,
                "document_version": claim.document_version,
                "chunk_id": chunk.chunk_id,
                "block_id": chunk.block_id,
                "locator": claim.locator.model_dump(mode="json"),
                "quote": claim.original_quote,
            }
        )
    query = result.plan.query
    days = query.compare_dates or (query.as_of or view.bench.today or date.today(),)
    candidates = [
        {
            "document_id": h.chunk.document.document_id,
            "title": h.chunk.document.title,
            "chunk_id": h.chunk.chunk_id,
            "block_id": h.chunk.block_id,
            "effective_dates": [day.isoformat() for day in days if valid_on(h.chunk.document, day)],
            "score": h.score,
            "lanes": h.lanes,
            "rerank_score": h.rerank_score,
            "locator": h.chunk.locator.model_dump(mode="json"),
        }
        for h in result.retrieval.candidates
    ]
    return {
        "request_id": request_id,
        "trace_id": result.trace_id,
        "run_id": result.run_id,
        **answer.model_dump(mode="json", include={"status", "reason_code", "answer", "verified", "claims"}),
        "citations": citations,
        "candidates": candidates,
        "timings_ms": result.timings_ms.copy(),
        "cache_status": result.cache_status,
        "degraded": list(result.retrieval.degraded),
        "debug": {
            "variants": result.plan.variants,
            "intents": result.plan.intents,
            "exclusions": result.retrieval.trace.get("excluded", [])[:100],
        },
    }


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(
    *,
    parsed: tuple[Parsed, ...] = (),
    originals: dict[str, bytes] | None = None,
    store: PostgresStore | None = None,
    cache: CivicCache | None = None,
    tokens: dict[str, Principal] | None = None,
    today: date | None = None,
    calendar: Calendar | None = None,
    options: Options = _DEFAULTS,
    summary: dict | None = None,
    vision_provider: VisionProvider | None = None,
    generator=None,
    verifier: SemanticVerifier | None = None,
    ranker=None,
    embedder=None,
    rewriter=None,
) -> FastAPI:
    users = {}
    for token, actor in (tokens or {}).items():
        if not _TOKEN.fullmatch(token) or actor.user_id == "anonymous":
            raise ValueError("invalid bearer configuration")
        users[sha256(token.encode()).digest()] = actor
    metrics = EvaluationSummary.model_validate(summary or {})
    catalog = Catalog(
        parsed,
        originals,
        store,
        cache,
        options,
        today,
        calendar,
        generator=generator,
        verifier=verifier,
        ranker=ranker,
        embedder=embedder,
        rewriter=rewriter,
    )
    traces = Traces(cache=cache)
    app = FastAPI(openapi_url=None, redirect_slashes=False)
    app.add_middleware(_Boundary, users=users, store=store)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": _INVALID}, status_code=422)

    @app.get("/v1/health")
    def health():
        count = sum(d.visibility == "public" for d in catalog.current().bench.documents)
        return {"status": "ok", "date": today or date.today(), "documents": count}

    @app.get("/v1/me")
    def me(request: Request):
        actor = request.state.actor
        return {"authenticated": actor != _ANONYMOUS, "can_publish": _publisher(actor)}

    @app.get("/v1/evaluation")
    def evaluation():
        return metrics

    @app.get("/v1/documents")
    def documents(
        request: Request,
        domain: Domain = "civic",
        search: str = "",
        region: str = "",
        version: Literal["current", "history", "all"] = "current",
        as_of: date | None = None,
        limit: int = 20,
        offset: int = 0,
    ):
        request.state.action = "search"
        if not 1 <= limit <= 100 or offset < 0 or len(search) > 256 or len(region) > 256:
            raise HTTPException(422, _INVALID)
        query = Query(question=search.strip(), domain=domain, region=region, as_of=as_of or today or date.today())
        view = catalog.current()
        matches = catalog.documents(view, request.state.actor, query, version)
        if view is not catalog.current():
            raise HTTPException(409, "目录已更新，请重试。")
        return {"items": [_public_document(d) for d in matches[offset : offset + limit]], "total": len(matches)}

    def find(view: Snapshot, key: str, actor: Principal, *, review: bool = False) -> Parsed:
        item = view.rows.get(key)
        if not item or pending(item) != review or not visible(item.document, actor):
            raise HTTPException(404, _MISSING)
        if review and not can_publish(item.document, actor):
            raise HTTPException(404, _MISSING)
        return item

    @app.get("/v1/documents/{document_id}")
    def detail(document_id: str, request: Request):
        request.state.action = "search"
        item = find(catalog.current(), document_id, request.state.actor)
        return {"document": _public_document(item.document), "blocks": item.blocks}

    @app.get("/v1/documents/{document_id}/original")
    def original(document_id: str, request: Request):
        request.state.action = "original"
        actor = request.state.actor
        view = catalog.current()
        doc = find(view, document_id, actor).document
        data = catalog.original(doc, actor)
        if not data or view is not catalog.current():
            raise HTTPException(404, _MISSING)
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(doc.filename or "document.bin", safe=""),
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    def ingest(doc: Document, data: bytes, actor: Principal, *, review: bool = False):
        previous = None if review else catalog.current().rows.get(doc.document_id)
        if previous and previous.document.model_copy(update={"status": "ACTIVE"}) == doc:
            parsed = previous
        else:
            try:
                parsed = parse_document(doc, data, provider=vision_provider)
            except ValueError:
                raise HTTPException(422, "无法解析文件，请核对文件格式和内容。") from None
        if review and parsed.needs_review:
            raise HTTPException(422, "仍需复核，未发布。")
        try:
            saved, duplicate = catalog.save(parsed, data, actor, review=review)
        except PermissionError:
            raise HTTPException(403, _DENIED) from None
        except ValueError:
            raise HTTPException(409, "文档标识、版本或生效日期冲突。") from None
        return {
            "document": _public_document(saved.document),
            "blocks": len(saved.blocks),
            "needs_review": pending(saved),
            "warnings": saved.warnings,
            "duplicate": duplicate,
        }

    @app.post("/v1/documents")
    async def upload(request: Request):
        request.state.action = "upload"
        actor = request.state.actor
        if not _publisher(actor):
            raise HTTPException(403, _DENIED)
        async with request.form(max_files=1, max_fields=1, max_part_size=16384) as form:
            file, metadata = form.get("file"), form.get("metadata")
            if not isinstance(file, UploadFile) or not isinstance(metadata, str):
                raise HTTPException(422, _INVALID)
            data = await file.read(_MAX_FILE + 1)
            if len(data) > _MAX_FILE:
                raise HTTPException(413, "文件不能超过 5 MiB。")
            try:
                doc = submission(metadata, file.filename, data, actor)
            except PermissionError:
                raise HTTPException(403, _DENIED) from None
            except (ValueError, TypeError, RecursionError):
                raise HTTPException(422, "文件名或文档信息无效。") from None
        return await run_in_threadpool(ingest, doc, data, actor)

    @app.get("/v1/review")
    def review(request: Request):
        request.state.action = "search"
        actor = request.state.actor
        if not _publisher(actor):
            raise HTTPException(403, _DENIED)
        rows = [
            _public_document(p.document)
            for p in catalog.current().rows.values()
            if pending(p) and can_publish(p.document, actor)
        ]
        return {"items": rows, "total": len(rows)}

    @app.post("/v1/review/{document_id}/reparse")
    def reparse(document_id: str, request: Request):
        request.state.action = "upload"
        actor = request.state.actor
        prior = find(catalog.current(), document_id, actor, review=True)
        data = catalog.original(prior.document, actor)
        if not data:
            raise HTTPException(404, _MISSING)
        doc = prior.document.model_copy(update={"status": "ACTIVE"})
        return ingest(doc, data, actor, review=True)

    @app.post("/v1/graphql")
    def graphql(request: Request, body: _GraphRequest):
        request.state.action = "graphql"
        if not store:
            raise HTTPException(503, "未配置数据库。")
        actor = request.state.actor
        view = catalog.current()
        result = execute_query(
            store,
            actor,
            body.query,
            body.variables or {},
            today=today or date.today(),
            search=lambda q: view.bench.ask(q, actor),
        )
        if view is not catalog.current():
            raise HTTPException(409, "目录已更新，请重试。")
        return result

    def respond(query: Query, request: Request, *, streaming: bool):
        state = request.state
        day = today or date.today()
        if streaming:
            first_sse = elapsed(state.started)
            yield _event("meta", {"request_id": state.request_id})
        try:
            for _ in range(2):
                view = catalog.current()
                result = catalog.ask(view, query, state.actor, day)
                dto = _dto(view, result, state.request_id)
                if view is catalog.current() and day == (today or date.today()):
                    break
            else:
                raise RuntimeError("catalog changed")
            revision, usage = view.revision, result.answer.usage
        except _FAILURES:
            revision, usage = "", {}
            dto = {
                "request_id": state.request_id,
                "trace_id": uuid4().hex,
                "run_id": uuid4().hex,
                "status": "system_error",
                "reason_code": "REQUEST_FAILED",
                "answer": _UNAVAILABLE,
                "verified": False,
                "claims": [],
                "citations": [],
                "candidates": [],
                "timings_ms": {},
                "cache_status": "disabled",
                "degraded": [],
                "debug": {"variants": [], "intents": [], "exclusions": []},
            }
        timings = dto["timings_ms"]
        if dto["verified"]:
            timings["first_verified"] = elapsed(state.started)
        if streaming:
            timings["first_sse"] = first_sse
            if dto["status"] != "system_error":
                timings["first_body"] = elapsed(state.started)
                for i in range(0, len(dto["answer"]), 48):
                    yield _event("delta", {"text": dto["answer"][i : i + 48]})
        timings["request_total"] = elapsed(state.started)
        traces.record(dto, state.actor, revision, day, usage)
        yield _event("final", dto) if streaming else dto

    @app.post("/v1/ask")
    def ask(query: _Question, request: Request):
        request.state.action = "ask"
        return next(respond(query, request, streaming=False))

    @app.post("/v1/ask/stream")
    def stream(query: _Question, request: Request):
        request.state.action = "ask"
        return StreamingResponse(
            respond(query, request, streaming=True), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get("/v1/traces/{trace_id}")
    def trace(trace_id: str, request: Request):
        request.state.action = "trace"
        record = traces.lookup(trace_id, request.state.actor, catalog.current().revision, today or date.today())
        if not record:
            raise HTTPException(404, _MISSING)
        return record

    return app
