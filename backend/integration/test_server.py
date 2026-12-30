import json
import os
import secrets
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from rag_app.core.server import demo_app, main


@pytest.fixture
def schema(monkeypatch):
    assert os.environ.get("CIVIC_PG_DSN"), "Set CIVIC_PG_DSN to the local test database"
    name = "bootstrap_" + uuid4().hex
    monkeypatch.setenv("CIVIC_PG_SCHEMA", name)
    return name


def test_postgres_restart_and_cache_isolation(tmp_path, monkeypatch, schema):
    assert os.environ.get("CIVIC_REDIS_URL"), (
        "Set CIVIC_REDIS_URL to the local test server"
    )
    staff, publisher = secrets.token_urlsafe(), secrets.token_urlsafe()
    monkeypatch.setenv("CIVIC_STAFF_TOKEN", staff)
    monkeypatch.setenv("CIVIC_PUBLISH_TOKEN", publisher)
    local = {"Authorization": "Bearer " + staff}
    author = {"Authorization": "Bearer " + publisher}
    catalog = "/v1/documents?version=all&limit=1"
    assert main(["migrate"]) == 0
    assert main(["migrate"]) == 0
    with TestClient(demo_app(tmp_path)) as client:
        assert client.get(catalog, headers=author).json()["total"] == 420
        assert client.get(catalog).json()["total"] == 400
        question = {"question": "云溪区社会组织首次申请社区书屋资助需要哪些材料？"}
        for actor, expected in (
            (local, "miss"),
            (local, "hit"),
            (author, "miss"),
            ({}, "miss"),
        ):
            answer = client.post("/v1/ask", headers=actor, json=question).json()
            assert answer["verified"] and answer["citations"]
            assert answer["cache_status"] == expected
        metadata = {
            "domain": "civic",
            "document_family_id": "upload",
            "document_number": "虚构〔2026〕1号",
            "document_version": "v1",
            "title": "云溪区合成测试资料",
            "region": "云溪区",
            "service_item": "合成测试",
            "applicable_object": "个人",
            "effective_from": "2026-08-01",
        }
        body = "合成测试材料。首次申请须提交表格。".encode()
        response = client.post(
            "/v1/documents",
            headers=author,
            data={"metadata": json.dumps(metadata)},
            files={"file": ("demo.txt", body, "text/plain")},
        )
        assert response.status_code == 200
        doc = response.json()["document"]
        assert doc["visibility"] == "restricted" and doc["status"] == "ACTIVE"
        path = f"/v1/documents/{doc['document_id']}/original"
        assert client.get(catalog, headers=author).json()["total"] == 421
        assert client.get(catalog, headers=local).json()["total"] == 420
        assert client.get(catalog).json()["total"] == 400
    restart = tmp_path / "fresh"
    assert main(["seed", "--root", str(restart)]) == 0
    with TestClient(demo_app(restart)) as client:
        assert not (restart / "corpus").exists()
        assert client.get(catalog, headers=author).json()["total"] == 421
        assert client.get(path, headers=author).content == body
        assert client.get(path, headers=local).status_code == 404
        assert client.get(path).status_code == 404


def test_import_is_immutable_and_stores_only_projected_rows(tmp_path, schema):
    stages = [f"S{i}" for i in range(5)]
    row = {
        "total": 80,
        "pass": 80,
        "fail": 0,
        "error": 0,
        "pending": 0,
        "internal": "omitted",
        "retrieval": {"final": {"recall@5": {"value": 1}, "mrr@5": {"value": 1}}},
        "timing": {"p95_ms": 42},
    }
    summary = json.dumps({"stages": dict.fromkeys(stages, row)}).encode()
    metrics = {"recall5": 1.0, "mrr5": 1.0, "latency_ms": 42.0}
    records = [
        {"case_id": f"{i:04d}", "status": "pass", "metrics": metrics}
        for i in range(1, 81)
    ]
    publication = json.dumps(dict.fromkeys(stages, records)).encode()
    manifest = {
        "split": "dev",
        "smoke": False,
        "cases": 80,
        "summary_sha256": sha256(summary).hexdigest(),
        "publication_sha256": sha256(publication).hexdigest(),
    }
    (tmp_path / "summary.json").write_bytes(summary)
    (tmp_path / "publication.json").write_bytes(publication)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    command = [
        "publish-evaluation",
        "--input",
        str(tmp_path),
        "--root",
        str(tmp_path / "demo"),
    ]
    assert main(command) == 0
    assert main(command) == 0
    approved = tmp_path / "demo/approved-evaluation.json"
    previous = approved.read_bytes()
    altered = json.loads(publication)
    altered["S4"][0]["metrics"]["latency_ms"] = 12.0
    replacement = json.dumps(altered).encode()
    manifest["publication_sha256"] = sha256(replacement).hexdigest()
    (tmp_path / "publication.json").write_bytes(replacement)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    assert main(command) != 0
    assert approved.read_bytes() == previous
    with psycopg.connect(os.environ["CIVIC_PG_DSN"]) as connection:
        runs = sql.Identifier(schema, "evaluation_runs")
        results = sql.Identifier(schema, "evaluation_results")
        configs = connection.execute(
            sql.SQL("SELECT config FROM {}").format(runs)
        ).fetchall()
        assert len(configs) == 5
        assert all(
            "internal" not in config and config["total"] == 80 for (config,) in configs
        )
        stored = connection.execute(
            sql.SQL(
                "SELECT status, metrics, count(*) FROM {} GROUP BY status, metrics"
            ).format(results)
        ).fetchall()
        assert stored == [("pass", metrics, 400)]
