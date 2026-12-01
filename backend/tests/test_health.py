from fastapi.testclient import TestClient

from rag_app.main import create_app


def test_health_ok():
    client = TestClient(create_app())
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "rag-backend",
        "verification": "process_only",
    }


def test_unknown_route_404():
    client = TestClient(create_app())
    assert client.get("/api/nope").status_code == 404
