from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_app.main import create_app

FILENAME = "demo-equipment.csv"
SOURCE = Path(__file__).resolve().parents[2] / "examples" / FILENAME


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(runtime_path=tmp_path)) as client:
        yield client


def upload(client, filename=FILENAME, content=None):
    if content is None:
        content = SOURCE.read_bytes()
    return client.post("/api/documents", files={"file": (filename, content)})


def test_empty_upload(client):
    assert upload(client, content=b"").status_code == 400


def test_unsupported_upload(client):
    assert upload(client, filename="test.exe").status_code == 415


def test_csv_upload(client):
    response = upload(client)
    assert response.status_code == 201
    assert response.json()["status"] == "uploaded"


def test_duplicate_upload(client):
    doc_id = upload(client).json()["doc_id"]
    response = upload(client)
    assert response.status_code == 409
    assert response.json()["detail"]["doc_id"] == doc_id


def test_csv_parse(client):
    doc_id = upload(client).json()["doc_id"]
    response = client.post(f"/api/documents/{doc_id}/parse")
    assert response.status_code == 202
    assert response.json() == {"accepted": True}
    document, = client.get("/api/documents").json()
    assert document["status"] == "parsed"
    assert document["block_count"] == 2


def test_csv_first_block(client):
    doc_id = upload(client).json()["doc_id"]
    client.post(f"/api/documents/{doc_id}/parse")
    first = client.get(f"/api/documents/{doc_id}/blocks").json()[0]
    assert first["locator"]["row"] == 1
    assert "DEMO-01" in first["text"]


def test_blocks_require_parsed_document(client):
    doc_id = upload(client).json()["doc_id"]
    assert client.get(f"/api/documents/{doc_id}/blocks").status_code == 409
