import json
import re
from hashlib import sha256
from threading import Lock
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

from .eligibility import visible
from .models import Options, Principal, Query, Result

_Kind = Literal["answer", "query"]
_MAX_BYTES = 2 * 1024 * 1024
_TAG_SIZE = sha256().digest_size
_PERSONAL = re.compile(
    rb"@|(?<![a-zA-Z0-9])(?:1[3-9]\d{9}|\d{17}[\dXx])(?![a-zA-Z0-9])"
)
_BAD_DATA = (ValueError, TypeError, KeyError, RecursionError, OverflowError)
_CALC_FIELDS = {
    "op",
    "inputs",
    "steps",
    "result",
    "unit",
    "input_source",
    "rule_claim_id",
    "citation_id",
    "document_id",
    "document_version",
    "chunk_id",
    "original_quote",
}
_CALC_INPUTS = {
    "base",
    "amount",
    "unit",
    "percent",
    "cap",
    "accepted_on",
    "workdays",
    "include_start",
}
_CALC_STEPS = {"op", "result", "digits", "date", "working", "count"}


def _json(data: dict) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _checksum(key: str, generation: bytes, value: bytes) -> bytes:
    return sha256(key.encode() + b"\0" + generation + b"\0" + value).digest()


def _safe_calculation(calc: dict) -> bool:
    if calc.keys() != _CALC_FIELDS or calc["op"] not in ("subsidy", "deadline"):
        return False
    fields = {k: v for k, v in calc.items() if k not in ("inputs", "steps")}
    if not all(isinstance(value, str) for value in fields.values()):
        return False
    inputs, steps = calc["inputs"], calc["steps"]
    if not isinstance(inputs, dict) or not inputs.keys() <= _CALC_INPUTS:
        return False
    if not isinstance(steps, list) or any(
        not isinstance(step, dict) or not step.keys() <= _CALC_STEPS for step in steps
    ):
        return False
    return all(
        isinstance(v, (str, int, float))
        for row in (inputs, *steps)
        for v in row.values()
    )


def restore_result(payload: dict) -> Result:
    """Restore a validated cache hit. The caller rechecks current evidence and permissions."""
    return Result.model_validate(
        {
            **payload,
            "request_id": uuid4().hex,
            "trace_id": uuid4().hex,
            "run_id": uuid4().hex,
            "cache_status": "hit",
        }
    )


def _check_answer(result: Result, query: Query, principal: Principal) -> None:
    answer, retrieval, planned = result.answer, result.retrieval, result.plan.query
    if (
        not answer.verified
        or answer.status != "answered"
        or answer.reason_code != "OK"
        or not answer.answer.strip()
        or not answer.claims
        or not answer.citations
        or retrieval.error is not None
        or retrieval.degraded
        or result.plan.clarify
        or planned.domain != query.domain
        or planned.history != query.history
        or any(
            getattr(planned, name) != value
            for name, value in query.model_dump(exclude_defaults=True).items()
        )
        or not all(_safe_calculation(calc) for calc in answer.calculations)
    ):
        raise ValueError("not a verified answer for this question")

    sources = set()
    for evidence in retrieval.context:
        for chunk in (evidence.chunk, *evidence.members):
            doc = chunk.document
            if (
                not doc.synthetic
                or doc.domain != query.domain
                or not visible(doc, principal)
            ):
                raise ValueError("inaccessible evidence")
            sources.add(
                (
                    evidence.citation_id,
                    doc.document_id,
                    doc.document_version,
                    chunk.chunk_id,
                )
            )
    if set(answer.citations) != {claim.citation_id for claim in answer.claims} or any(
        (claim.citation_id, claim.document_id, claim.document_version, claim.chunk_id)
        not in sources
        for claim in answer.claims
    ):
        raise ValueError("missing evidence")


def _project(
    payload: dict, kind: _Kind, query: Query, principal: Principal, *, storing: bool
) -> dict:
    if kind == "query":
        if set(payload) != {"document_ids"} or not isinstance(
            payload["document_ids"], list
        ):
            raise ValueError("expected only a document list")
        refs = Query(question="", document_ids=payload["document_ids"])
        return refs.model_dump(mode="json", include={"document_ids"})

    given = query.model_dump(mode="json")
    if not storing:
        plan = payload["plan"]
        plan["query"] = given | plan["query"]
        plan["normalized"] = query.question
        plan["variants"] = [query.question]
        payload = dict(payload, request_id="cached", run_id="cached", trace_id="cached")
    result = Result.model_validate_json(_json(payload), strict=True)
    _check_answer(result, query, principal)
    data = result.model_dump(
        mode="json",
        include={"plan": True, "answer": True, "retrieval": {"context"}},
        exclude={"answer": {"usage"}},
    )
    if storing:
        plan = data["plan"]
        plan["query"] = {k: v for k, v in plan["query"].items() if v != given[k]}
        for field in ("normalized", "variants", "rewrite_reason"):
            del plan[field]
        return data
    return dict(data, request_id="cached", run_id="cached", trace_id="cached")


class CivicCache:
    """Use a snapshot of revisions, ACLs and date as version. Include prompt configuration in model."""

    def __init__(self, url: str, *, ttl: int = 60, namespace: str = "civic"):
        if type(ttl) is not int or ttl <= 0 or not namespace.strip():
            raise ValueError("positive TTL and namespace required")
        self._ttl = ttl
        self._prefix = f"{namespace}:cache:v1"
        self._generation = f"{self._prefix}:generation"
        self._lock = Lock()
        self._counts = dict.fromkeys(
            ("hits", "misses", "writes", "invalidations", "errors", "rejected"), 0
        )
        try:
            if parse_qs(urlsplit(url).query).keys() - {"db"}:
                raise ValueError("unsupported Redis connection options")
            self._redis = Redis.from_url(
                url,
                socket_connect_timeout=0.05,
                socket_timeout=0.075,
                retry=Retry(NoBackoff(), 0),
            )
        except (ValueError, RedisError):
            self._redis = None

    def _count(self, *events: str) -> None:
        with self._lock:
            for event in events:
                self._counts[event] += 1

    def stats(self) -> dict:
        with self._lock:
            counts = self._counts.copy()
        reads = counts["hits"] + counts["misses"]
        return dict(counts, hit_rate=counts["hits"] / reads if reads else 0.0)

    def _key(
        self,
        query: Query,
        principal: Principal,
        version: str,
        model: str,
        options: Options,
        kind: _Kind,
    ) -> str:
        if (
            kind not in ("query", "answer")
            or not isinstance(version, str)
            or not version.strip()
            or not isinstance(model, str)
            or not model.strip()
            or not options.version_filter
            or (kind == "answer" and not options.verify)
        ):
            raise ValueError("uncacheable request")
        scope = {
            "query": query.model_dump(mode="json"),
            "principal": principal.model_dump(mode="json"),
            "version": version,
            "model": model,
            "options": options.model_dump(mode="json"),
        }
        return f"{self._prefix}:{kind}:{sha256(_json(scope)).hexdigest()}"

    def get(
        self,
        query: Query,
        principal: Principal,
        *,
        version: str,
        model: str,
        options: Options,
        kind: _Kind = "answer",
    ) -> dict | None:
        payload, _ = self.read(
            query, principal, version=version, model=model, options=options, kind=kind
        )
        return payload

    def read(
        self,
        query: Query,
        principal: Principal,
        *,
        version: str,
        model: str,
        options: Options,
        kind: _Kind = "answer",
    ) -> tuple[dict | None, bool]:
        """Return the payload and whether this read failed to access Redis."""
        try:
            key = self._key(query, principal, version, model, options, kind)
            if self._redis is None:
                raise RedisError()
            generation, raw = self._redis.mget([self._generation, key])
            if not generation or raw is None:
                self._count("misses")
                return None, False
            if len(raw) > _MAX_BYTES:
                raise ValueError("oversize entry")
            checksum, value = raw[:_TAG_SIZE], raw[_TAG_SIZE:]
            if checksum != _checksum(key, generation, value):
                self._count("misses")
                return None, False
            payload = _project(json.loads(value), kind, query, principal, storing=False)
        except (RedisError, OSError):
            self._count("misses", "errors")
            return None, True
        except _BAD_DATA:
            self._count("misses", "rejected")
            return None, False
        self._count("hits")
        return payload, False

    def put(
        self,
        query: Query,
        principal: Principal,
        payload: dict,
        *,
        version: str,
        model: str,
        options: Options,
        kind: _Kind = "answer",
    ) -> bool:
        try:
            key = self._key(query, principal, version, model, options, kind)
            value = _json(_project(payload, kind, query, principal, storing=True))
            if len(value) + _TAG_SIZE > _MAX_BYTES or _PERSONAL.search(value):
                raise ValueError("oversize or sensitive entry")
            if self._redis is None:
                raise RedisError()
            generation = self._redis.getex(self._generation, ex=2 * self._ttl)
            if generation is None:
                generation = uuid4().hex.encode()
                if not self._redis.set(
                    self._generation, generation, ex=2 * self._ttl, nx=True
                ):
                    generation = self._redis.get(self._generation)
            if not generation:
                raise RedisError()
            raw = _checksum(key, generation, value) + value
            if not self._redis.set(key, raw, ex=self._ttl):
                raise RedisError()
        except (RedisError, OSError):
            self._count("errors")
            return False
        except _BAD_DATA:
            self._count("rejected")
            return False
        self._count("writes")
        return True

    def invalidate(self) -> bool:
        try:
            if self._redis is None or not self._redis.set(
                self._generation, uuid4().hex, ex=2 * self._ttl
            ):
                raise RedisError()
        except (RedisError, OSError):
            self._count("errors")
            return False
        self._count("invalidations")
        return True
