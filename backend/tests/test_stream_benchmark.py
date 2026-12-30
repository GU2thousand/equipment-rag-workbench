import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import stream_benchmark

    return stream_benchmark


def test_every_cold_request_has_a_new_key_and_a_warm_replay(bench):
    groups = list(bench.batches(5))
    cold = [row.as_of for batch in groups for row in batch if row.scenario == "cold"]
    hot = [row.as_of for batch in groups for row in batch if row.scenario == "hot"]
    assert len(cold) == len(set(cold)) == 25
    assert hot == cold
    assert {len(group) for group in groups} == {1, 4}


def test_cli_rejects_remote_redis_and_keeps_existing_results(bench, monkeypatch, tmp_path, capsys):
    path = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["stream_benchmark.py", "--output", str(path)])
    monkeypatch.setenv("CIVIC_REDIS_URL", "redis://example.invalid")
    with pytest.raises(SystemExit) as failure:
        bench.main()
    assert failure.value.code == 2 and "127.0.0.1" in capsys.readouterr().err
    assert not path.exists()
    path.write_text("original")
    monkeypatch.setenv("CIVIC_REDIS_URL", "redis://127.0.0.1")
    with pytest.raises(SystemExit) as conflict:
        bench.main()
    assert conflict.value.code == 2 and path.read_text() == "original"


def event(name, payload):
    return f"event: {name}\r\ndata: {json.dumps(payload, ensure_ascii=False)}\r\n\r\n"


def replay(bench, name, stream, status=200):
    class Fragments(httpx.AsyncByteStream):
        async def __aiter__(self):
            for byte in stream.encode():
                yield bytes([byte])

    def reply(request):
        return httpx.Response(status, headers={"content-type": "text/event-stream"}, stream=Fragments())

    async def request():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply), base_url="http://test") as client:
            return await bench.measure(client, bench.Sample(name, 1, 1, "2026-10-01"))

    return asyncio.run(request())


def success(**changes):
    result = {
        "status": "answered", "reason_code": "OK", "verified": True, "answer": "设备登记单",
        "cache_status": "miss", "degraded": [], "claims": [{"document_id": "stream-0"}],
        "citations": [{"document_id": "stream-0", "quote": "申请材料为设备登记单。"}],
        "timings_ms": {"dense": 3, "bm25": 1, "rerank": 2, "rrf": 1, "retrieval": 6},
    }
    return event("meta", {}) + event("delta", {"text": "设备登记单"}) + event("final", result | changes)


def test_fragmented_utf8_is_one_verified_answer_and_has_no_model_token(bench):
    sample = replay(bench, "cold", success())
    assert sample.available and sample.error is None
    assert sample.ttft_ms is None
    assert 0 <= sample.first_event_ms < sample.first_body_ms < sample.first_verified_ms <= sample.total_ms
    assert bench.summarize([sample])["phases_ms"]["dense"]["p50"] == 3


def test_wrong_cache_flags_and_unverified_or_protected_answers_fail(bench):
    assert replay(bench, "hot", success()).error == "unexpected_cache_status"
    assert replay(bench, "cold", success(cache_status="hit")).error == "unexpected_cache_status"
    assert replay(bench, "hot", success(cache_status="hit", timings_ms={"cache_read": 2})).error is None
    assert replay(bench, "hot", success(cache_status="hit")).error == "replayed_retrieval_timings"
    row = replay(bench, "cold", success(verified=False))
    assert not row.available and row.first_verified_ms is None and row.error == "invalid_answer"
    leak = replay(bench, "cold", success(candidates=[{"document_id": bench.RESTRICTED}]))
    assert not leak.available and leak.error == "restricted_content"


def test_faults_must_be_observable_and_generation_errors_reduce_availability(bench):
    missed = replay(bench, "dense_timeout", success(cache_status="disabled"))
    assert missed.error == "unexpected_degradation"
    instant = replay(bench, "rerank_timeout", success(cache_status="disabled", degraded=["RERANK_TIMEOUT"]))
    assert instant.error == "timeout_stream_order"
    outage = replay(bench, "redis_down", success(cache_status="unavailable", degraded=["REDIS_UNAVAILABLE"]))
    assert outage.available and outage.error is None
    failure = event("meta", {}) + event("final", {
        "status": "system_error", "reason_code": "GENERATION_FAILED", "verified": False,
        "answer": "生成失败", "cache_status": "disabled", "degraded": [], "claims": [], "citations": [],
        "timings_ms": {"dense": 3, "bm25": 1, "rerank": 2, "rrf": 1},
    })
    row = replay(bench, "generator_failure", failure)
    assert row.error is None and not row.available and row.first_body_ms is row.first_verified_ms is None
    assert bench.summarize([row])["availability"] == 0
    draft = failure.replace("event: final", event("delta", {"text": "草稿"}) + "event: final")
    assert replay(bench, "generator_failure", draft).error == "unsafe_generation_failure"


def test_partial_events_http_failures_and_nulls_remain_in_the_denominator(bench):
    partial = replay(bench, "cold", event("meta", {}) + event("delta", {"text": "  "}))
    assert partial.error == "missing_final" and partial.first_body_ms is None
    rejected = replay(bench, "cold", "", 503)
    assert rejected.http == 503 and rejected.first_event_ms is None
    report = bench.summarize([partial, rejected, replay(bench, "cold", success())])
    assert report["requests"] == 3 and report["answers"] == 1
    assert sum(report["errors"].values()) == 2
    assert report["client"]["total_ms"]["n"] == 3
    assert report["client"]["first_verified_ms"]["n"] == 1
    assert report["client"]["ttft_ms"]["p95"] is None
    assert bench.distribution([None, *range(1, 21)]) == {"n": 20, "p50": 10.5, "p95": 19, "min": 1, "max": 20}
