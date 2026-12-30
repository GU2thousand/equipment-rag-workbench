"""Measure client receipt times for the local CivicKB SSE endpoint. Uses synthetic data only."""

import argparse
import asyncio
import json
import math
import os
import platform
import socket
import statistics
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI
from rag_app.core.api import create_app
from rag_app.core.cache import CivicCache
from rag_app.core.models import Block, Document, Options, Parsed
from rag_app.core.retrieval import LocalRanker
from rag_app.core.vectors import LocalEmbedder

TODAY = date(2026, 10, 1)
QUESTION = "云溪区自助报修申请材料是什么？"
PUBLIC = "设备登记单"
RESTRICTED = "内部专用回执"
OPTIONS = Options(rerank=True)
SLOW_MS = 500
WIDTHS = (1, 4)
SCENARIOS = ("normal", "cold", "hot", "dense_timeout", "rerank_timeout", "redis_down", "generator_failure")
DEGRADED = {"dense_timeout": "DENSE_TIMEOUT", "rerank_timeout": "RERANK_TIMEOUT", "redis_down": "REDIS_UNAVAILABLE"}
CACHE = {"cold": "miss", "hot": "hit", "redis_down": "unavailable"}


def fixture() -> tuple[Parsed, ...]:
    rows = []
    for i in range(420):
        item = "自助报修" if i < 2 else f"网点{i}登记"
        material = (PUBLIC, RESTRICTED)[i] if i < 2 else f"网点{i}申请表"
        text = f"申请材料为{material}。"
        document = Document(
            document_id=RESTRICTED if i == 1 else f"stream-{i}",
            document_family_id=f"service-{i}",
            document_number=f"演示〔2024〕{i + 1}号",
            document_version="1",
            source_hash=sha256(text.encode()).hexdigest(),
            title=f"云溪区{item}办理指南",
            service_item=item,
            region="云溪区",
            applicable_object="不限",
            effective_from=date(2024, 1, 1),
            visibility="restricted" if i == 1 else "public",
            roles=("staff",) if i == 1 else (),
        )
        rows.append(Parsed(document=document, blocks=(Block(block_id="materials", original_text=text),)))
    return tuple(rows)


class SlowEmbedder(LocalEmbedder):
    delayed = False

    def embed(self, texts):
        if self.delayed:
            time.sleep(SLOW_MS / 1000)
        return super().embed(texts)


class SlowRanker(LocalRanker):
    def rank(self, question, candidates):
        time.sleep(SLOW_MS / 1000)
        return super().rank(question, candidates)


def fail_generation(plan, context):
    raise RuntimeError("synthetic failure")


def applications(rows, cache, unavailable):
    embedder = SlowEmbedder()
    app = FastAPI()
    for name, providers in {
        "normal": {},
        "cached": {"cache": cache},
        "dense_timeout": {"embedder": embedder},
        "rerank_timeout": {"ranker": SlowRanker("civic")},
        "redis_down": {"cache": unavailable},
        "generator_failure": {"generator": fail_generation},
    }.items():
        app.mount(f"/{name}", create_app(parsed=rows, options=OPTIONS, today=TODAY, **providers))
    embedder.delayed = True
    return app


@contextmanager
def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not worker.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("benchmark server failed to start")
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(10)
            if worker.is_alive():
                raise RuntimeError("benchmark server failed to stop")


@dataclass
class Sample:
    scenario: str
    concurrency: int
    iteration: int
    as_of: str
    http: int | None = None
    status: str | None = None
    reason: str | None = None
    cache: str | None = None
    degraded: list[str] = field(default_factory=list)
    phases_ms: dict[str, float] = field(default_factory=dict)
    ttft_ms: float | None = None
    first_event_ms: float | None = None
    first_body_ms: float | None = None
    first_verified_ms: float | None = None
    total_ms: float | None = None
    available: bool = False
    error: str | None = None


def check(sample: Sample, final: dict, body: str) -> str | None:
    name = sample.scenario
    sample.status = final["status"]
    sample.reason = final["reason_code"]
    sample.cache = final["cache_status"]
    sample.degraded = final["degraded"]
    sample.phases_ms = final["timings_ms"]
    if RESTRICTED in body or RESTRICTED in str(final):
        return "restricted_content"
    if name == "generator_failure":
        if (sample.status != "system_error" or sample.reason != "GENERATION_FAILED"
                or final["verified"] or final["claims"] or final["citations"] or body
                or not final["answer"].strip() or PUBLIC in final["answer"]):
            return "unsafe_generation_failure"
    else:
        if body != final["answer"]:
            return "delta_mismatch"
        if (sample.first_verified_ms is None or sample.reason != "OK" or PUBLIC not in body
                or not final["claims"] or not final["citations"]
                or any(c["document_id"] != "stream-0" or PUBLIC not in c["quote"] for c in final["citations"])):
            return "invalid_answer"
        sample.available = True
    if sample.cache != CACHE.get(name, "disabled"):
        return "unexpected_cache_status"
    if sample.degraded != ([DEGRADED[name]] if name in DEGRADED else []):
        return "unexpected_degradation"
    if name == "hot":
        return "replayed_retrieval_timings" if "retrieval" in sample.phases_ms else None
    if not {"dense", "bm25", "rrf", "rerank"} <= sample.phases_ms.keys():
        return "missing_stage_timings"
    if name in ("dense_timeout", "rerank_timeout"):
        budget = OPTIONS.dense_ms if name == "dense_timeout" else OPTIONS.rerank_ms
        if (sample.first_event_ms >= budget or sample.first_verified_ms < budget
                or not budget <= sample.phases_ms["retrieval"] < SLOW_MS):
            return "timeout_stream_order"
        best = final["candidates"][0]
        if name == "dense_timeout" and set(best["lanes"]) != {"bm25"}:
            return "wrong_dense_fallback"
        if name == "rerank_timeout" and best["rerank_score"] is not None:
            return "wrong_rerank_fallback"
    return None


async def events(response):
    name, lines = "", []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            lines.append(line[5:])
        elif not line and lines:
            yield name, json.loads("\n".join(lines))
            name, lines = "", []
    if lines or name:
        raise ValueError("truncated event")


async def measure(client: httpx.AsyncClient, sample: Sample) -> Sample:
    mount = "cached" if sample.scenario in ("cold", "hot") else sample.scenario
    query = {"question": QUESTION, "as_of": sample.as_of}
    final, body = None, []
    start = time.perf_counter()
    try:
        async with client.stream("POST", f"/{mount}/v1/ask/stream", json=query) as response:
            sample.http = response.status_code
            response.raise_for_status()
            if not response.headers["content-type"].startswith("text/event-stream"):
                raise ValueError("expected SSE")
            async for event, data in events(response):
                elapsed = (time.perf_counter() - start) * 1000
                if RESTRICTED in str(data):
                    sample.error = "restricted_content"
                if sample.first_event_ms is None:
                    sample.first_event_ms = elapsed
                    if event != "meta":
                        raise ValueError("missing meta")
                elif final is not None:
                    raise ValueError("event after final")
                elif event == "delta":
                    body.append(data["text"])
                    if data["text"].strip() and sample.first_body_ms is None:
                        sample.first_body_ms = elapsed
                elif event == "final":
                    final = data
                    if final["status"] == "answered" and final["verified"] is True:
                        sample.first_verified_ms = elapsed
                else:
                    raise ValueError("unexpected event")
        sample.total_ms = (time.perf_counter() - start) * 1000
        if not sample.error:
            sample.error = check(sample, final, "".join(body)) if final else "missing_final"
    except (httpx.HTTPError, ValueError, KeyError, IndexError, AttributeError, TypeError) as exc:
        sample.error = sample.error or type(exc).__name__
    if sample.total_ms is None:
        sample.total_ms = (time.perf_counter() - start) * 1000
    return sample


def distribution(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return {"n": 0, "p50": None, "p95": None, "min": None, "max": None}
    return {
        "n": len(values), "p50": statistics.median(values), "p95": values[math.ceil(0.95 * len(values)) - 1],
        "min": values[0], "max": values[-1],
    }


def summarize(rows: list[Sample]) -> dict:
    metrics = ("ttft_ms", "first_event_ms", "first_body_ms", "first_verified_ms", "total_ms")
    phases = sorted({k for row in rows for k in row.phases_ms})
    available = sum(r.available for r in rows)
    return {
        "requests": len(rows), "answers": available, "availability": available / len(rows),
        "cache": Counter(r.cache or "unknown" for r in rows),
        "reason": Counter(r.reason or "unknown" for r in rows),
        "degraded": Counter(flag for r in rows for flag in r.degraded),
        "errors": Counter(r.error for r in rows if r.error),
        "client": {k: distribution(getattr(r, k) for r in rows) for k in metrics},
        "phases_ms": {k: distribution(r.phases_ms.get(k) for r in rows) for k in phases},
    }


def batches(rounds):
    for i in range(rounds):
        offset = 0
        for width in WIDTHS if i % 2 == 0 else reversed(WIDTHS):
            dates = [(TODAY - timedelta(days=i * sum(WIDTHS) + offset + j)).isoformat() for j in range(width)]
            for name in SCENARIOS:
                yield [Sample(name, width, i + 1, day) for day in dates]
            offset += width


async def run(url, rounds):
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
        for response in await asyncio.gather(*(client.get("/normal/v1/health") for _ in range(max(WIDTHS)))):
            response.raise_for_status()
        samples = []
        for batch in batches(rounds):
            samples.extend(await asyncio.gather(*(measure(client, item) for item in batch)))
        return samples


def benchmark(redis_url: str, rounds: int) -> dict:
    rows = fixture()
    cache = CivicCache(redis_url, namespace=f"stream-{uuid4().hex}")
    with socket.socket() as refused:
        refused.bind(("127.0.0.1", 0))
        outage = CivicCache(f"redis://127.0.0.1:{refused.getsockname()[1]}", namespace=f"stream-{uuid4().hex}")
        with serve(applications(rows, cache, outage)) as url:
            before = os.getloadavg()
            start, cpu = time.perf_counter(), time.process_time()
            samples = asyncio.run(run(url, rounds))
            wall_s, cpu_s = time.perf_counter() - start, time.process_time() - cpu
    return {
        "environment": {
            "os": platform.system(), "machine": platform.machine(), "python": platform.python_version(),
            "uvicorn": uvicorn.__version__, "httpx": httpx.__version__, "logical_cpus": os.cpu_count(),
            "load_before": before, "load_after": os.getloadavg(), "wall_s": wall_s, "process_cpu_s": cpu_s,
        },
        "rounds": rounds, "synthetic_documents": len(rows), "options": OPTIONS.model_dump(),
        "injected_ms": SLOW_MS, "redis": cache.stats(), "unavailable_redis": outage.stats(),
        "errors": sum(r.error is not None for r in samples),
        "summary": {
            f"{name}/{width}": summarize([s for s in samples if s.scenario == name and s.concurrency == width])
            for name in SCENARIOS for width in WIDTHS
        },
        "samples": [asdict(s) for s in samples],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 5 <= args.rounds <= 100:
        parser.error("choose 5 to 100 rounds")
    url = os.getenv("CIVIC_REDIS_URL", "")
    target = urlsplit(url)
    if target.scheme != "redis" or target.hostname != "127.0.0.1":
        parser.error("set CIVIC_REDIS_URL to a test Redis on 127.0.0.1")
    if args.output.exists():
        parser.error("choose a new output file")
    report = benchmark(url, args.rounds)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        output.write("\n")
    print(f"{len(report['samples'])} requests, {report['errors']} unexpected outcomes")
    return int(report["errors"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
