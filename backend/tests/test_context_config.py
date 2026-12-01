import pytest
from fastapi.testclient import TestClient

from rag_app.main import create_app


@pytest.mark.parametrize(("final_k", "budget", "count"), [(5,6000,5), (15,6000,10), (15,30000,15)])
def test_w1_configuration_is_reflected_in_actual_context(tmp_path, monkeypatch, final_k, budget, count):
    received = []
    monkeypatch.setenv("TOP_K", "30")
    monkeypatch.setenv("FINAL_K", str(final_k))
    monkeypatch.setenv("CONTEXT_MAX_CHARS", str(budget))
    def retrieve(_question, top_k):
        received.append(top_k)
        return [{"chunk_id": str(i), "doc_id": "fixture", "text": "证" * 600, "locator": {}}
                for i in range(top_k)]
    class Model:
        def complete(self, messages):
            return '{"status":"answered","answer":"回答 [c1]","citations":["c1"],"missing":""}', "stop", None
    with TestClient(create_app(tmp_path, model_factory=Model, answer_retriever=retrieve)) as client:
        response = client.post("/api/ask", json={"question": "测试"})
        assert response.status_code == 200
        trace = client.get("/api/traces/" + response.json()["run_id"]).json()
    assert received == [30]
    assert len(trace["candidates"]) == 30 and len(trace["context"]) == count
    assert trace["selection"]["max_chars"] == budget and trace["selection"]["text_chars"] == count * 600
