"""Bounded subject-scoped traces. No queries, excerpts, provider messages or identity fields."""

import json
import logging
from collections import OrderedDict
from datetime import date
from threading import Lock
from time import monotonic

from .cache import CivicCache
from .models import Principal

_LOG = logging.getLogger(__name__)
_FIELDS = ("request_id", "trace_id", "run_id", "status", "reason_code", "timings_ms", "cache_status", "degraded")


def elapsed(start: float) -> float:
    return (monotonic() - start) * 1000


class Traces:
    def __init__(self, *, cache: CivicCache | None = None, capacity: int = 256, ttl: float = 900):
        self._cache = cache
        self._capacity = capacity
        self._ttl = ttl
        self._records = OrderedDict()
        self._lock = Lock()

    def record(self, dto: dict, actor: Principal, revision: str, day: date, usage: dict) -> None:
        trace = {key: dto[key] for key in _FIELDS}
        trace["usage"] = {
            name: value
            for name, value in usage.items()
            if name in {"input_chars", "output_chars", "input_tokens", "output_tokens", "cost"}
            and type(value) in (int, float)
            and value >= 0
        }
        if usage.get("model") == "extractive-v1":
            trace["usage"]["model"] = "extractive-v1"
        alerts = []
        if trace["status"] == "system_error":
            alerts.append(trace["reason_code"])
        if trace["timings_ms"]["request_total"] > 5000:
            alerts.append("SLOW_ANSWER")
        alerts.extend(trace["degraded"])
        event = {"event": "ask", **trace, "alerts": alerts}
        if self._cache:
            stats = self._cache.stats()
            event["cache"] = {key: stats[key] for key in ("hits", "misses", "hit_rate", "errors")}
        _LOG.log(logging.WARNING if alerts else logging.INFO, json.dumps(event))
        if actor.user_id == "anonymous" or not revision:
            return
        with self._lock:
            self._records[trace["trace_id"]] = (actor, revision, day, monotonic(), trace)
            if len(self._records) > self._capacity:
                self._records.popitem(last=False)

    def lookup(self, trace_id: str, actor: Principal, revision: str, day: date) -> dict | None:
        with self._lock:
            saved = self._records.get(trace_id)
            if not saved or saved[:3] != (actor, revision, day) or monotonic() - saved[3] >= self._ttl:
                return None
            return saved[4]
