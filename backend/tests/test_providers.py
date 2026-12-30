import json
from datetime import date
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from rag_app.core.api import create_app
from rag_app.core.models import Block, Document, Options, Parsed, Principal
from rag_app.core.provider import StreamAdapter

TODAY = date(2026, 10, 1)
FACT = "受理后6个工作日办结。"
SOURCE = Parsed(
    document=Document(
        document_id="repair",
        document_family_id="roof",
        document_version="1",
        document_number="云服〔2026〕31号",
        title="云溪区屋面修缮申请指南",
        source_hash="a" * 64,
        region="云溪区",
        service_item="屋面修缮",
        applicable_object="个人",
        effective_from=date(2026, 1, 1),
    ),
    blocks=(Block(block_id="deadline", original_text=FACT),),
)
REQUEST = {"question": "云溪区个人办理屋面修缮的办理时限是多少？", "history": ["private-history"]}


def events(response):
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    return [
        (name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for name, data in (part.split("\n") for part in response.text.strip().split("\n\n"))
    ]


def test_semantic_veto_uses_authorized_evidence_without_history():
    seen = []

    def veto(claim, chunk, plan):
        seen.append((claim, chunk, plan))
        return False

    with TestClient(create_app(parsed=(SOURCE,), today=TODAY)) as client:
        control = client.post("/v1/ask", json=REQUEST).json()
    assert control["verified"] and FACT in control["answer"]
    assert "provider_ttft" not in control["timings_ms"]
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, verifier=veto)) as client:
        response = client.post("/v1/ask", json=REQUEST)
    body = response.json()
    assert (body["status"], body["reason_code"]) == ("refused", "UNSUPPORTED")
    assert not body["verified"] and not body["claims"] and not body["citations"]
    assert FACT not in response.text and "first_verified" not in body["timings_ms"]
    [(claim, chunk, plan)] = seen
    assert claim.original_quote == chunk.text == FACT
    assert not chunk.parent_text and not chunk.search_text
    assert plan.variants == (REQUEST["question"],)
    assert "private-history" not in json.dumps(plan.model_dump(mode="json"))


def test_verifier_cannot_be_bypassed_by_a_previous_answer_or_client_option():
    cache = Mock()
    cache.stats.return_value = {"hits": 0, "misses": 0, "hit_rate": 0, "errors": 0}
    verifier = Mock(side_effect=[True, False])
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, cache=cache, verifier=verifier)) as client:
        first = client.post("/v1/ask", json=REQUEST).json()
        replay = client.post("/v1/ask", json=REQUEST).json()
        assert client.post("/v1/ask", json={**REQUEST, "verifier": False}).status_code == 422
    assert first["verified"] and first["cache_status"] == "disabled"
    assert replay["status"] == "refused" and replay["reason_code"] == "UNSUPPORTED"
    cache.read.assert_not_called()
    cache.put.assert_not_called()


@pytest.mark.parametrize("failure", [TimeoutError("private-error"), ValueError("private-error"), 1])
def test_faulty_verifier_never_approves_or_counts_as_a_refusal(failure, caplog):
    verifier = Mock(side_effect=[failure])
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, verifier=verifier)) as client:
        response = client.post("/v1/ask/stream", json=REQUEST)
    (meta, _), (final, result) = events(response)
    assert (meta, final) == ("meta", "final")
    assert (result["status"], result["reason_code"]) == ("system_error", "VERIFICATION_FAILED")
    assert "private-error" not in response.text + caplog.text and FACT not in response.text


def test_stalled_verifier_shares_the_bounded_generation_budget():
    started, release, finished = Event(), Event(), Event()

    def stalled(*args):
        started.set()
        release.wait(3)
        finished.set()
        return True

    options = Options(generation_ms=100)
    try:
        with TestClient(create_app(parsed=(SOURCE,), today=TODAY, options=options, verifier=stalled)) as client:
            response = client.post("/v1/ask/stream", json=REQUEST)
        assert started.is_set() and not finished.is_set()
        _, (_, result) = events(response)
        assert (result["status"], result["reason_code"]) == ("system_error", "GENERATION_TIMEOUT")
        assert "first_verified" not in result["timings_ms"] and FACT not in response.text
    finally:
        release.set()
    assert finished.wait(1)


def test_positive_verdict_cannot_grant_support_to_a_forged_draft():
    def forged(*args):
        return {"status": "answered", "answer": "private-draft", "reason_code": "OK", "verified": True}

    verifier = Mock(return_value=True)
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, generator=forged, verifier=verifier)) as client:
        response = client.post("/v1/ask/stream", json=REQUEST)
    assert events(response)[-1][1]["reason_code"] == "UNSUPPORTED" and "private-draft" not in response.text
    verifier.assert_not_called()


def selection(messages):
    prompt = json.loads(messages[-1]["content"])
    return json.dumps({"claim_ids": [claim["claim_id"] for claim in prompt["claims"]]})


def test_unauthorized_document_never_reaches_either_provider():
    doc = SOURCE.document.model_copy(
        update={
            "visibility": "restricted",
            "roles": ("staff",),
            "departments": ("private-office",),
            "owner": "private-owner",
        }
    )
    authorized = Principal(user_id="reader", roles=("staff",), regions=(doc.region,), departments=doc.departments)
    token = uuid4().hex
    model = Mock()
    model.stream.side_effect = lambda messages: [("delta", selection(messages)), ("finish", "stop"), ("done", None)]
    verifier = Mock(return_value=False)
    app = create_app(
        parsed=(SOURCE.model_copy(update={"document": doc}),),
        today=TODAY,
        generator=StreamAdapter(model),
        verifier=verifier,
        tokens={token: authorized},
    )
    with TestClient(app) as client:
        denied = client.post("/v1/ask", json=REQUEST).json()
        assert denied["candidates"] == [] and "provider_ttft" not in denied["timings_ms"]
        model.stream.assert_not_called()
        verifier.assert_not_called()
        permitted = client.post("/v1/ask/stream", json=REQUEST, headers={"Authorization": f"Bearer {token}"})
    assert events(permitted)[-1][1]["reason_code"] == "UNSUPPORTED" and FACT not in permitted.text
    assert FACT in str(model.stream.call_args) and "private-" not in str(model.stream.call_args)
    _, chunk, plan = verifier.call_args.args
    assert not plan.query.history and not chunk.document.roles and not chunk.document.departments
    assert chunk.document.owner is None


def test_ttft_starts_at_provider_call_and_only_provider_counts_reach_trace(monkeypatch, caplog):
    clock = [0.0]
    monkeypatch.setattr("rag_app.core.provider.monotonic", lambda: clock[0])
    token = uuid4().hex
    model = Mock()

    def stream(messages):
        clock[0] = 0.001
        return packets(messages)

    def packets(messages):
        yield "delta", ""
        clock[0] = 0.002
        payload = selection(messages)
        yield "delta", payload[:1]
        clock[0] = 0.003
        yield "delta", payload[1:]
        yield "finish", "stop"
        yield (
            "usage",
            {
                "prompt_tokens": 37,
                "completion_tokens": 12,
                "cost": 888,
                "model": "private-model",
                "input_tokens": 999,
                "provider_ttft": 99,
            },
        )
        yield "done", None

    model.stream.side_effect = stream
    app = create_app(
        parsed=(SOURCE,), today=TODAY, generator=StreamAdapter(model), tokens={token: Principal(user_id="reviewer")}
    )
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        response = client.post("/v1/ask/stream", json=REQUEST)
        feed = events(response)
        result = feed[-1][1]
        trace = client.get("/v1/traces/" + result["trace_id"]).json()
    assert result["verified"] and FACT in result["answer"]
    assert "".join(data["text"] for event, data in feed if event == "delta") == result["answer"]
    assert "claim_ids" not in response.text and "private-model" not in response.text + caplog.text
    assert "private-history" not in str(model.stream.call_args)
    assert trace["usage"] == {"input_tokens": 37, "output_tokens": 12}
    times = result["timings_ms"]
    assert trace["timings_ms"] == times and times["provider_ttft"] == 2
    assert times["first_sse"] <= times["first_verified"] <= times["first_body"] <= times["request_total"]


@pytest.mark.parametrize("invalid", [True, -1, 1.5, "3", 2**63])
def test_malformed_token_counts_are_omitted(invalid, caplog):
    def stream(messages):
        yield "delta", selection(messages)
        yield "finish", "stop"
        yield "usage", {"prompt_tokens": invalid, "completion_tokens": 0}
        yield "done", None

    caplog.set_level("INFO", logger="rag_app.core.telemetry")
    model = Mock()
    model.stream.side_effect = stream
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, generator=StreamAdapter(model))) as client:
        assert client.post("/v1/ask", json=REQUEST).json()["verified"]
    [log] = [json.loads(r.message) for r in caplog.records if r.name == "rag_app.core.telemetry"]
    assert log["usage"] == {"output_tokens": 0}


def test_stream_selects_rules_and_server_computes_then_verifies():
    rule = "补贴按核定费用的30%计算，最高1200元，按四舍五入保留两位小数。"
    source = SOURCE.model_copy(update={"blocks": (Block(block_id="rule", original_text=rule),)})
    question = "云溪区个人办理屋面修缮，核定费用为500元，能领多少补贴？"
    model = Mock()
    model.stream.side_effect = lambda messages: [("delta", selection(messages)), ("finish", "stop"), ("done", None)]
    seen = []

    def verifier(claim, chunk, plan):
        seen.append(claim.support)
        return True

    with TestClient(create_app(parsed=(source,), today=TODAY, generator=StreamAdapter(model), verifier=verifier)) as c:
        body = c.post("/v1/ask", json={"question": question}).json()
    assert body["verified"] and "150.00元" in body["answer"]
    assert seen == ["extractive", "calculation"] and "provider_ttft" in body["timings_ms"]
    assert "150.00" not in str(model.stream.call_args)


@pytest.mark.parametrize(
    "packets",
    [
        [("delta", '{"claim_ids":[]}'), ("finish", "length"), ("done", None)],
        [("delta", '{"claim_ids":[]}'), ("finish", "stop")],
        [("delta", '{"claim_ids":[]}'), ("done", None)],
        [("delta", '{"claim_ids":[]}'), ("finish", "stop"), ("finish", "stop"), ("done", None)],
        [("delta", '{"claim_ids":[]}'), ("finish", "stop"), ("done", None), ("delta", "private-draft")],
        [("delta", '{"claim_ids":[],"claim_ids":[]}'), ("finish", "stop"), ("done", None)],
        [("delta", '{"claim_ids":["unknown"]}'), ("finish", "stop"), ("done", None)],
        [("delta", '{"claim_ids":[],"verified":true,"usage":{"input_tokens":9}}'), ("finish", "stop"), ("done", None)],
        [("delta", "private-draft"), ("finish", "stop"), ("done", None)],
        [("delta", {"claim_ids": []}), ("finish", "stop"), ("done", None)],
    ],
)
def test_invalid_provider_stream_is_a_system_error_with_no_draft(packets, caplog):
    model = Mock()
    model.stream.return_value = packets
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, generator=StreamAdapter(model))) as client:
        response = client.post("/v1/ask/stream", json=REQUEST)
    (meta, _), (final, result) = events(response)
    assert (meta, final) == ("meta", "final")
    assert (result["status"], result["reason_code"]) == ("system_error", "GENERATION_FAILED")
    assert not result["verified"] and not result["claims"] and not result["citations"]
    assert "private-draft" not in response.text + caplog.text and FACT not in response.text


def test_duplicate_valid_choice_is_rejected():
    def duplicate(messages):
        [claim_id] = json.loads(selection(messages))["claim_ids"]
        yield "delta", json.dumps({"claim_ids": [claim_id, claim_id]})
        yield "finish", "stop"
        yield "done", None

    model = Mock()
    model.stream.side_effect = duplicate
    with TestClient(create_app(parsed=(SOURCE,), today=TODAY, generator=StreamAdapter(model))) as client:
        result = client.post("/v1/ask", json=REQUEST).json()
    assert result["reason_code"] == "GENERATION_FAILED" and not result["claims"]
