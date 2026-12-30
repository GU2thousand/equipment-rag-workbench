import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from rag_app.core.api import create_app
from rag_app.core.cache import CivicCache
from rag_app.core.models import Options, Principal
from rag_app.core.parsing import Recognition
from rag_app.core.telemetry import Traces

DAY = date(2026, 10, 1)
META = {
    "domain": "civic",
    "document_family_id": "garden",
    "document_version": "1",
    "document_number": "桑服〔2025〕11号",
    "title": "云溪区雨水花园申请指南",
    "service_item": "雨水花园",
    "applicable_object": "个人",
    "effective_from": "2025-01-01",
    "region": "云溪区",
}
QUESTION = {"question": "云溪区个人办理雨水花园的办理时限是多少？"}
DATA = "受理后5个工作日办结。".encode()
NEXT = {"document_version": "2", "effective_from": "2026-01-01"}
STAFF = Principal(user_id="a", roles=("staff",), regions=("云溪区",), departments=("便民中心",))
PEOPLE = {
    "staff": STAFF,
    "other": STAFF.model_copy(update={"user_id": "b"}),
    "publish": STAFF.model_copy(
        update={"user_id": "p", "roles": ("publisher", "staff"), "regions": ("云溪区", "市级", "")}
    ),
    "district": STAFF.model_copy(update={"user_id": "d", "regions": ("石桥区",), "roles": ("admin",)}),
    "department": STAFF.model_copy(update={"user_id": "h", "departments": ("其他",)}),
    "role": STAFF.model_copy(update={"user_id": "r", "roles": ("viewer",)}),
}
KEYS = {name: uuid4().hex for name in PEOPLE}
TOKENS = {KEYS[name]: person for name, person in PEOPLE.items()}


def auth(name):
    return {"Authorization": f"Bearer {KEYS[name]}"} if name else {}


def upload(client, data=DATA, actor="publish", filename="指南.txt", **fields):
    return client.post(
        "/v1/documents",
        headers=auth(actor),
        files={"file": (filename, data)},
        data={"metadata": json.dumps(META | fields, ensure_ascii=False)},
    )


@pytest.fixture
def client():
    with TestClient(create_app(tokens=TOKENS, today=DAY)) as session:
        yield session


def test_auth_precedes_body_parsing_and_credentials_are_server_side(client):
    for value in ("Bearer bad", "Basic abc", "", "Bearer  " + KEYS["staff"]):
        denied = client.post("/v1/ask", content="{", headers={"authorization": value})
        assert denied.status_code == 401
        assert denied.headers["cache-control"] == "private, no-store"
        assert "Authorization" in denied.headers["vary"]
    assert client.get("/v1/me").json() == {"authenticated": False, "can_publish": False}
    assert client.get("/v1/me", headers=auth("publish")).json() == {"authenticated": True, "can_publish": True}
    invalid = client.post("/v1/ask", json=QUESTION | {"roles": ["staff"], "user": "private-value"})
    assert invalid.status_code == 422 and "private-value" not in invalid.text
    assert client.post("/v1/graphql", json={"query": "{ documents { id } }"}).status_code == 503
    for role in (None, "staff", "district"):
        assert upload(client, actor=role).status_code == 403
    assert upload(client, departments=["便民中心", "其他"]).status_code == 403
    assert upload(client, filename="../file.txt").status_code == 422
    assert upload(client, b"x" * (5 * 1024 * 1024 + 1)).status_code == 413
    assert upload(client, status="ACTIVE", source_hash="a" * 64).status_code == 422
    assert upload(client, owner="a").status_code == 422


def test_debug_candidates_use_the_resolved_policy_dates_even_without_a_form_date(client):
    first = upload(client).json()["document"]
    second = upload(client, "受理后3个工作日办结。".encode(), supersedes=first["document_id"], **NEXT).json()["document"]
    for prefix, dates in [
        ("按2025年12月31日，", {first["document_id"]: ["2025-12-31"]}),
        ("比较2025年12月31日与2026年1月1日，", {
            first["document_id"]: ["2025-12-31"], second["document_id"]: ["2026-01-01"],
        }),
    ]:
        payload = {"question": prefix + QUESTION["question"], "as_of": None}
        result = client.post("/v1/ask", json=payload, headers=auth("staff")).json()
        assert result["verified"]
        assert {c["document_id"]: c["effective_dates"] for c in result["candidates"]} == dates
        assert client.post("/v1/ask", json=payload).json()["candidates"] == []


def test_scoped_documents_immutable_original_answer_trace_and_negative_controls(client):
    result = upload(client).json()
    document = result["document"]
    path = "/v1/documents/" + document["document_id"]
    assert not result["duplicate"] and document["visibility"] == "restricted"
    assert not document.keys() & {"roles", "departments", "owner"}
    assert client.get("/v1/health").json() == {"status": "ok", "date": DAY.isoformat(), "documents": 0}
    assert client.get("/v1/documents?search=花园&limit=1", headers=auth("staff")).json()["total"] == 1
    source = client.get(path + "/original", headers=auth("staff"))
    assert source.content == DATA and source.headers["content-disposition"].startswith("attachment")
    assert source.headers["x-content-type-options"] == "nosniff"
    (block,) = client.get(path, headers=auth("staff")).json()["blocks"]
    answer = client.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()
    assert answer["verified"] and answer["status"] == "answered"
    assert answer["citations"][0]["block_id"] == answer["candidates"][0]["block_id"] == block["block_id"]
    assert answer["citations"][0]["quote"] == block["original_text"] == DATA.decode()
    trace = "/v1/traces/" + answer["trace_id"]
    owner = client.get(trace, headers=auth("staff"))
    assert owner.json()["request_id"] == answer["request_id"]
    assert QUESTION["question"] not in owner.text and DATA.decode() not in owner.text
    assert client.get(trace, headers=auth("other")).status_code == 404
    for name in (None, "district", "department", "role"):
        headers = auth(name)
        assert client.get("/v1/documents?version=all&limit=1", headers=headers).json() == {"items": [], "total": 0}
        for denied in (path, path + "/original", trace):
            assert client.get(denied, headers=headers).status_code == 404
        for route in ("/v1/ask", "/v1/ask/stream"):
            response = client.post(route, json=QUESTION, headers=headers)
            assert DATA.decode() not in response.text and document["document_id"] not in response.text
    assert upload(client, **NEXT).is_success
    assert client.get(trace, headers=auth("staff")).status_code == 404


def test_updates_are_idempotent_and_preserve_point_in_time_and_originals(client):
    first = upload(client, visibility="public").json()["document"]
    previous = first["document_id"]
    assert upload(client, b"changed", visibility="public").status_code == 409
    assert upload(client, **NEXT, supersedes=previous).status_code == 409
    second = upload(client, "受理后3个工作日办结。".encode(), visibility="public", **NEXT).json()["document"]
    assert second["supersedes"] == previous
    replay = upload(client, visibility="public").json()
    assert replay["duplicate"] and replay["document"]["status"] == "DEPRECATED"
    assert client.get("/v1/documents").json()["items"] == [second]
    assert client.get("/v1/documents?version=history").json()["items"] == [replay["document"]]
    assert client.get("/v1/documents?as_of=2025-12-31").json()["items"] == [replay["document"]]
    assert client.get(f"/v1/documents/{previous}/original").content == DATA
    current = client.post("/v1/ask", json=QUESTION).json()
    assert "3个工作日" in current["answer"] and "5个工作日" not in current["answer"]
    assert client.post("/v1/ask", json=QUESTION | {"document_ids": [previous]}).json()["citations"] == []
    assert "5个工作日" in client.post("/v1/ask", json=QUESTION | {"as_of": "2025-12-31"}).json()["answer"]
    assert client.get("/v1/traces/" + current["trace_id"]).status_code == 404


def test_duplicate_race_creates_one_version(client):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: upload(client).json(), range(4)))
    assert sum(not r["duplicate"] for r in results) == 1
    assert client.get("/v1/documents", headers=auth("staff")).json()["total"] == 1


def test_review_reparses_the_same_bytes_before_publication():
    class LocalReader:
        name = "synthetic"
        version = "1"
        confidence = 0.2
        calls = 0

        def recognize(self, data, **kwargs):
            self.calls += 1
            assert data == image.getvalue()
            return Recognition(text=DATA.decode(), confidence=self.confidence)

    image = BytesIO()
    Image.new("RGB", (8, 8), "white").save(image, format="PNG")
    provider = LocalReader()
    with TestClient(create_app(tokens=TOKENS, today=DAY, vision_provider=provider)) as session:
        pending = upload(session, image.getvalue(), filename="scan.png", visibility="public").json()
        doc = pending["document"]
        assert pending["needs_review"] and doc["status"] == "PENDING_REVIEW"
        assert upload(session, image.getvalue(), filename="scan.png", visibility="public").json()["duplicate"]
        assert provider.calls == 1
        assert session.get("/v1/documents?version=all", headers=auth("publish")).json()["total"] == 0
        assert session.get("/v1/review", headers=auth("staff")).status_code == 403
        assert session.get("/v1/review", headers=auth("publish")).json()["items"] == [doc]
        assert session.get("/v1/documents/" + doc["document_id"] + "/original").status_code == 404
        assert session.post("/v1/ask", json=QUESTION).json()["candidates"] == []
        path = f"/v1/review/{doc['document_id']}/reparse"
        assert session.post(path, headers=auth("district")).status_code == 404
        assert session.post(path, headers=auth("publish")).status_code == 422
        provider.confidence = 0.99
        assert session.post(path, headers=auth("publish")).json()["document"]["status"] == "ACTIVE"
        assert session.get("/v1/review", headers=auth("publish")).json()["total"] == 0
        assert session.post("/v1/ask", json=QUESTION).json()["verified"]


def test_unsafe_options_are_rejected():
    for opts in (Options(verify=False), Options(version_filter=False)):
        with pytest.raises(ValueError):
            create_app(options=opts)


def events(response):
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "private, no-store"
    return [
        (event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for event, data in (part.split("\n") for part in response.text.strip().split("\n\n"))
    ]


def test_event_stream_only_sends_the_verified_result_and_keeps_request_ids(client, caplog):
    caplog.set_level("INFO", logger="rag_app.core.telemetry")
    upload(client)
    response = client.post("/v1/ask/stream", json=QUESTION, headers=auth("staff"))
    stream = events(response)
    assert stream[0][0] == "meta" and stream[-1][0] == "final"
    result = stream[-1][1]
    assert result["verified"] and result["request_id"] == stream[0][1]["request_id"] == response.headers["x-request-id"]
    assert "".join(chunk["text"] for event, chunk in stream if event == "delta") == result["answer"]
    timings = result["timings_ms"]
    assert timings["first_sse"] <= timings["first_verified"] <= timings["first_body"] <= timings["request_total"]
    record = client.get("/v1/traces/" + result["trace_id"], headers=auth("staff")).json()
    assert record["timings_ms"] == timings and record["usage"]["cost"] == 0
    assert result["trace_id"] in caplog.text
    assert not any(value in caplog.text for value in (KEYS["staff"], QUESTION["question"], DATA.decode()))
    refused = events(client.post("/v1/ask/stream", json=QUESTION))
    assert refused[-1][1]["status"] in {"refused", "clarify"} and "first_verified" not in refused[-1][1]["timings_ms"]
    assert "".join(x["text"] for e, x in refused if e == "delta") == refused[-1][1]["answer"]


@pytest.mark.parametrize("failure", [True, False])
def test_model_faults_and_unverified_drafts_never_reach_the_stream(failure, caplog):
    def model(*args):
        if failure:
            raise RuntimeError("sensitive-provider-error")
        return {"status": "answered", "answer": "unverified-private-draft", "reason_code": "OK", "verified": True}

    with TestClient(create_app(tokens=TOKENS, today=DAY, generator=model)) as session:
        upload(session)
        response = session.post("/v1/ask/stream", json=QUESTION, headers=auth("staff"))
        stream = events(response)
        result = stream[-1][1]
        assert result["status"] == ("system_error" if failure else "refused")
        assert not result["verified"] and "first_verified" not in result["timings_ms"]
        if failure:
            assert [event for event, _ in stream] == ["meta", "final"]
            assert "GENERATION_FAILED" in caplog.text
        for unsafe in ("unverified-private-draft", "sensitive-provider-error"):
            assert unsafe not in response.text and unsafe not in caplog.text


def test_concurrent_publish_before_first_delta_rechecks_the_current_version():
    started, release = Event(), Event()

    class PauseRanker:
        def rank(self, question, candidates):
            started.set()
            release.wait(timeout=5)
            return [{**row, "rerank_score": 0.9} for row in candidates], None

    app = create_app(tokens=TOKENS, today=DAY, options=Options(rerank=True, rerank_ms=5000), ranker=PauseRanker())
    with TestClient(app) as session, ThreadPoolExecutor(max_workers=1) as pool:
        upload(session)
        future = pool.submit(session.post, "/v1/ask/stream", json=QUESTION, headers=auth("staff"))
        try:
            assert started.wait(timeout=3)
            assert upload(session, "受理后3个工作日办结。".encode(), **NEXT).is_success
        finally:
            release.set()
        response = future.result(timeout=5)
        result = events(response)[-1][1]
        assert result["verified"] and "3个工作日" in result["answer"]
        assert "5个工作日" not in response.text
        assert all(c["document_version"] == "2" for c in result["citations"])


def test_redis_unavailable_falls_back_with_the_same_acl(caplog):
    cache = CivicCache("invalid://")
    with TestClient(create_app(tokens=TOKENS, today=DAY, cache=cache)) as session:
        upload(session)
        result = session.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()
        assert result["cache_status"] == "unavailable" and result["verified"]
        assert "REDIS_UNAVAILABLE" in result["degraded"] and "REDIS_UNAVAILABLE" in caplog.text
        assert "hit_rate" in caplog.text and "hit_rate" not in result
        for actor in (None, "district", "department", "role"):
            assert session.get("/v1/documents", headers=auth(actor)).json()["total"] == 0
            assert session.post("/v1/ask", json=QUESTION, headers=auth(actor)).json()["candidates"] == []


def test_only_public_aggregates_can_leave_the_evaluation_endpoint():
    stage = {"stage": "S1", "passed": 1, "total": 2, "pending": 1, "errors": 0, "case": "private-case"}
    summary = {"mode": "offline-synthetic-dev", "stages": [stage], "history": ["private-history"]}
    with TestClient(create_app(summary=summary)) as session:
        response = session.get("/v1/evaluation")
        assert response.json()["stages"][0]["passed"] == 1 and "private-" not in response.text


def test_no_empty_question_or_ambiguous_authentication(client):
    for route in ("/v1/ask", "/v1/ask/stream"):
        assert client.post(route, json={"question": "  "}).status_code == 422
        headers = list(auth("staff").items()) + list(auth("other").items())
        assert client.post(route, json=QUESTION, headers=headers).status_code == 401


def test_poisoned_and_stale_cache_data_cannot_supply_a_different_subject_or_version():
    class ReplayCache:
        payload = None

        def read(self, *args, **kwargs):
            return self.payload, False

        def put(self, query, user, payload, **kwargs):
            if self.payload is None:
                self.payload = payload
            return True

        def invalidate(self):
            return False

        def stats(self):
            return {"hits": 0, "misses": 0, "hit_rate": 0, "errors": 0}

    cache = ReplayCache()
    with TestClient(create_app(tokens=TOKENS, today=DAY, cache=cache)) as session:
        upload(session)
        first = session.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()
        assert first["verified"] and "5个工作日" in first["answer"]
        for actor in ("district", "department", "role", None):
            response = session.post("/v1/ask", json=QUESTION, headers=auth(actor))
            assert "5个工作日" not in response.text and response.json()["candidates"] == []
        evidence = cache.payload["retrieval"]["context"][0]
        original = evidence["chunk"]["text"]
        evidence["chunk"]["text"] = "错误内容"
        rejected = session.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()
        assert rejected["cache_status"] == "miss" and "5个工作日" in rejected["answer"]
        evidence["chunk"]["text"] = original
        assert upload(session, "受理后3个工作日办结。".encode(), **NEXT).is_success
        current = session.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()
        assert current["cache_status"] == "miss" and "3个工作日" in current["answer"]


def test_newer_version_cannot_silently_widen_visibility_or_revive_an_older_one(client):
    upload(client)
    assert upload(client, visibility="public", **NEXT).status_code == 409
    assert client.get("/v1/documents?version=all").json()["total"] == 0
    assert upload(
        client, "受理后9个工作日办结。".encode(), document_version="3", effective_from="2027-01-01"
    ).is_success
    assert "5个工作日" in client.post("/v1/ask", json=QUESTION, headers=auth("staff")).json()["answer"]
    assert client.get("/v1/documents?version=history", headers=auth("staff")).json()["total"] == 0
    assert (
        client.get("/v1/documents?as_of=2027-01-01", headers=auth("staff")).json()["items"][0]["document_version"]
        == "3"
    )


def test_traces_expire_and_are_bound_to_the_subject_and_permission_snapshot():
    record = {
        "trace_id": "a",
        "request_id": "r",
        "run_id": "j",
        "status": "refused",
        "reason_code": "UNCOVERED",
        "timings_ms": {"request_total": 1},
        "cache_status": "disabled",
        "degraded": [],
    }
    traces = Traces(capacity=1)
    traces.record(record, STAFF, "catalog-1", DAY, {})
    assert traces.lookup("a", STAFF, "catalog-1", DAY)
    reduced = STAFF.model_copy(update={"departments": ()})
    assert traces.lookup("a", reduced, "catalog-1", DAY) is None
    assert traces.lookup("a", STAFF, "catalog-2", DAY) is None
    traces.record(record | {"trace_id": "b"}, STAFF, "catalog-1", DAY, {})
    assert traces.lookup("a", STAFF, "catalog-1", DAY) is None
    expired = Traces(ttl=0)
    expired.record(record, STAFF, "catalog-1", DAY, {})
    assert expired.lookup("a", STAFF, "catalog-1", DAY) is None


def test_catalog_keeps_domain_and_identity_separate_before_pagination(client):
    civic = upload(client, aliases=["雨水小园"], visibility="public").json()["document"]
    equipment = upload(
        client,
        "设备保修期为12个月。".encode(),
        domain="equipment",
        title="维护手册",
        region="",
        service_item="",
        applicable_object="",
        visibility="public",
    ).json()["document"]
    assert civic["document_id"] != equipment["document_id"]
    assert client.get("/v1/documents?search=小园").json() == {"total": 1, "items": [civic]}
    assert client.get("/v1/documents?domain=equipment").json() == {"total": 1, "items": [equipment]}
    assert client.get("/v1/documents?offset=1&limit=1").json() == {"total": 1, "items": []}
    rejected = client.post("/v1/ask", json=QUESTION | {"document_ids": [equipment["document_id"]]})
    assert rejected.json()["citations"] == [] and rejected.json()["candidates"] == []
