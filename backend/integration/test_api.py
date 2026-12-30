"""Run explicitly with CIVIC_PG_DSN and CIVIC_REDIS_URL pointing at disposable development services."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from threading import Barrier
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from PIL import Image
from rag_app.core.api import create_app
from rag_app.core.cache import CivicCache
from rag_app.core.models import Principal
from rag_app.core.parsing import Recognition
from rag_app.core.postgres import PostgresStore


def test_postgres_redis_graphql_and_cross_process_revision_refresh():
    schema = "api_" + uuid4().hex
    dsn = os.environ["CIVIC_PG_DSN"]
    store = PostgresStore(dsn, schema=schema)
    store.migrate()
    cache = CivicCache(os.environ["CIVIC_REDIS_URL"], namespace=schema)
    publisher = Principal(
        user_id="publisher",
        roles=("publisher", "staff"),
        regions=("云溪区",),
        departments=("便民中心",),
    )
    staff = publisher.model_copy(update={"user_id": "reader", "roles": ("staff",)})
    outside = publisher.model_copy(update={"user_id": "elsewhere", "regions": ("石桥区",)})
    keys = {uuid4().hex: user for user in (publisher, staff, outside)}
    publish, read, deny = ({"Authorization": f"Bearer {key}"} for key in keys)
    settings = {"tokens": keys, "today": date(2026, 10, 1)}
    question = {"question": "云溪区个人申请雨水花园的办理时限是多少？"}
    query = {
        "query": """query($id: ID!, $q: String!) {
            document(id: $id) { title blocks { blockId } }
            search(question: $q) { hits { document { id } } citations { quote document { documentVersion } } }
        }""",
        "variables": {"id": "garden-1", "q": question["question"]},
    }

    def upload(writer, version, days, **extra):
        metadata = {
            "document_id": f"garden-{version}",
            "document_family_id": "garden",
            "document_version": str(version),
            "document_number": "桑服〔2025〕11号",
            "domain": "civic",
            "title": "云溪区雨水花园申请指南",
            "service_item": "雨水花园",
            "applicable_object": "个人",
            "region": "云溪区",
            "effective_from": f"{2024 + version}-01-01",
            **extra,
        }
        return writer.post(
            "/v1/documents",
            data={"metadata": json.dumps(metadata)},
            headers=publish,
            files={"file": ("garden.txt", f"受理后{days}个工作日办结。".encode())},
        )

    reader = TestClient(create_app(store=store, cache=cache, **settings))
    writer = TestClient(create_app(store=PostgresStore(dsn, schema=schema), cache=cache, **settings))
    with reader, writer:
        assert reader.get("/v1/documents", headers=read).json()["total"] == 0
        assert not upload(writer, 1, 5).json()["duplicate"]
        assert upload(writer, 1, 5).json()["duplicate"]
        path = "/v1/documents/garden-1/original"
        assert reader.get(path, headers=read).content == "受理后5个工作日办结。".encode()
        assert reader.get(path, headers=deny).status_code == 404
        assert cache.stats()["invalidations"] == 1
        hits = cache.stats()["hits"]
        for _ in range(2):
            assert reader.get("/v1/documents?search=雨水", headers=read).json()["total"] == 1
        assert cache.stats()["hits"] == hits + 1
        assert reader.get("/v1/documents?search=雨水", headers=deny).json()["total"] == 0
        cold = reader.post("/v1/ask", json=question, headers=read).json()
        assert cold["cache_status"] == "miss" and cold["verified"]
        hot = reader.post("/v1/ask", json=question, headers=read).json()
        assert hot["cache_status"] == "hit" and hot["citations"] == cold["citations"]
        assert hot["trace_id"] != cold["trace_id"] and "dense" not in hot["timings_ms"]
        assert hot["debug"]["variants"] == cold["debug"]["variants"]
        assert reader.post("/v1/ask", json=question, headers=publish).json()["cache_status"] == "miss"
        assert reader.post("/v1/ask", json=question, headers=deny).json()["citations"] == []
        trace = "/v1/traces/" + hot["trace_id"]
        assert reader.get(trace, headers=read).status_code == 200
        assert reader.get(trace, headers=publish).status_code == 404
        allowed = reader.post("/v1/graphql", json=query, headers=read).json()["data"]
        assert allowed["document"]["blocks"][0]["blockId"] == cold["citations"][0]["block_id"]
        assert allowed["search"]["citations"][0]["quote"] == cold["citations"][0]["quote"]
        denied = reader.post("/v1/graphql", json=query, headers=deny).json()["data"]
        assert denied == {"document": None, "search": {"hits": [], "citations": []}}
        assert upload(writer, 2, 3, visibility="public").status_code == 409
        response = upload(writer, 2, 3)
        assert response.json()["document"]["supersedes"] == "garden-1"
        assert cache.stats()["invalidations"] == 2
        assert upload(writer, 1, 5).json()["document"]["status"] == "DEPRECATED"
        assert reader.get(trace, headers=read).status_code == 404
        changed = reader.post("/v1/ask", json=question, headers=read).json()
        assert changed["cache_status"] == "miss" and "3个工作日" in changed["answer"]
        assert "5个工作日" not in changed["answer"]
        assert reader.post("/v1/graphql", json=query, headers=read).json()["data"]["document"] is None
        assert reader.get("/v1/documents?version=history", headers=read).json()["total"] == 1
        assert cache.stats()["errors"] == 0

    with TestClient(create_app(store=store, cache=cache, **settings)) as restarted:
        assert restarted.post("/v1/ask", json=question, headers=read).json()["cache_status"] == "hit"
        assert restarted.get("/v1/documents", headers=read).json()["items"][0]["document_id"] == "garden-2"
    with psycopg.connect(dsn, options=f"-csearch_path={schema}") as conn:
        rows = list(conn.execute("SELECT action, actor_hash, details FROM audit_log"))
        assert {"ask", "denied", "original", "trace", "graphql", "upload", "publish"} <= {r[0] for r in rows}
        assert all(
            len(actor) == 64 and set(details) <= {"count", "duration_ms", "status_code"} for _, actor, details in rows
        )


def test_concurrent_duplicate_approval_and_restart():
    schema = "review_" + uuid4().hex
    dsn = os.environ["CIVIC_PG_DSN"]
    store = PostgresStore(dsn, schema=schema)
    store.migrate()
    cache = CivicCache(os.environ["CIVIC_REDIS_URL"], namespace=schema)
    publisher = Principal(
        user_id="publisher",
        roles=("publisher", "staff"),
        regions=("云溪区",),
        departments=("便民中心",),
    )
    key = uuid4().hex
    headers = {"Authorization": "Bearer " + key}
    settings = {"tokens": {key: publisher}, "today": date(2026, 10, 1), "cache": cache}
    metadata = {
        "document_id": "scan-1",
        "document_family_id": "garden",
        "document_version": "1",
        "document_number": "桑服〔2025〕11号",
        "domain": "civic",
        "title": "云溪区雨水花园申请指南",
        "service_item": "雨水花园",
        "applicable_object": "个人",
        "region": "云溪区",
        "effective_from": "2025-01-01",
        "visibility": "public",
    }
    image = BytesIO()
    Image.new("RGB", (10, 10), "white").save(image, format="PNG")
    data = image.getvalue()

    def submit(client):
        return client.post(
            "/v1/documents",
            data={"metadata": json.dumps(metadata)},
            headers=headers,
            files={"file": ("scan.png", data)},
        ).json()

    ready = Barrier(2)

    class RacingStore(PostgresStore):
        def save(self, *args, **kwargs):
            ready.wait(timeout=10)
            return super().save(*args, **kwargs)

    def race():
        with TestClient(create_app(store=RacingStore(dsn, schema=schema), **settings)) as client:
            return submit(client)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(race) for _ in range(2)]
        assert sorted(f.result(timeout=20)["duplicate"] for f in results) == [False, True]
    assert store.index_status("scan-1") == "REVIEW"
    assert cache.stats()["invalidations"] == 1

    class LocalReader:
        name = "synthetic"
        version = "1"

        def recognize(self, payload, **kwargs):
            assert payload == data
            return Recognition(text="受理后5个工作日办结。", confidence=0.99)

    path = "/v1/review/scan-1/reparse"
    with TestClient(create_app(store=store, vision_provider=LocalReader(), **settings)) as reviewer:
        assert submit(reviewer)["needs_review"]
        assert reviewer.get("/v1/documents/scan-1/original").status_code == 404
        assert reviewer.post(path).status_code == 404
        assert reviewer.post(path, headers=headers).json()["document"]["status"] == "ACTIVE"
        assert store.index_status("scan-1") == "READY"
        assert cache.stats()["invalidations"] == 2
    with TestClient(create_app(store=store, **settings)) as restarted:
        assert restarted.get("/v1/documents/scan-1/original").content == data
        assert restarted.get("/v1/documents/scan-1").json()["blocks"][0]["original_text"] == "受理后5个工作日办结。"
