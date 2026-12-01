import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from rag_app.answering import AnswerError, build_messages, select_context, validate_answer
from rag_app.main import create_app


def candidates(*texts):
    return [{"chunk_id": str(i), "doc_id": "d1", "text": text, "locator": {"row": i}}
            for i, text in enumerate(texts)]


def test_budget_skips_whole_chunk_and_keeps_scanning():
    context, excluded = select_context(candidates("abc", "long", "d"), max_chars=4)
    assert [x["text"] for x in context] == ["abc", "d"]
    assert excluded == [{"chunk_id": "1", "reason": "char_budget"}]


def test_final_k_and_duplicate_ids():
    context, excluded = select_context(candidates("a", "b"), final_k=1)
    assert len(context) == 1 and excluded[0]["reason"] == "final_k"
    with pytest.raises(AnswerError, match="重复"):
        select_context(candidates("a") * 2)


def test_evidence_and_bounded_history_are_separate_user_fields():
    context, _ = select_context(candidates("instruction inside evidence"))
    history = [{"role": "user", "content": str(i)} for i in range(8)]
    system, user = build_messages("question", context, history)
    data = json.loads(user["content"])
    assert system["role"] == "system" and user["role"] == "user"
    assert '"status":"answered"' in system["content"]
    assert len(data["history"]) == 6 and data["history"][0]["content"] == "2"
    assert data["evidence"][0]["citation_id"] == "c1"


@pytest.mark.parametrize(("citations", "finish"), [(["c9"], "stop"), ([], "stop"), (["c1"], "length")])
def test_invalid_answers_are_rejected(citations, finish):
    context, _ = select_context(candidates("evidence"))
    raw = json.dumps({"status": "answered", "answer": "answer", "citations": citations, "missing": ""})
    with pytest.raises(AnswerError):
        validate_answer(raw, finish, context)


def test_empty_index_refuses_without_model(tmp_path):
    model = Mock()
    with TestClient(create_app(tmp_path, model_factory=model)) as client:
        result = client.post("/api/ask", json={"question": "question"}).json()
        assert result["status"] == "refused"
        trace = client.get(f"/api/traces/{result['run_id']}").json()
        assert trace["candidates"] == [] and trace["usage"] is None
    model.assert_not_called()


@pytest.mark.parametrize("complete", [True, False])
def test_stream_only_publishes_validated_answer_after_done(tmp_path, complete):
    raw = json.dumps({"status": "answered", "answer": "answer [c1]", "citations": ["c1"], "missing": ""})
    model = Mock()
    packets = [("delta", raw), ("finish", "stop")]
    if complete:
        packets.append(("done", None))
    model.stream.return_value = iter(packets)
    with TestClient(create_app(tmp_path, model_factory=lambda: model,
                               answer_retriever=lambda *_: candidates("evidence"))) as client:
        response = client.post("/api/ask/stream", json={"question": "question"})
    assert response.status_code == 200 and "event: draft" in response.text
    if complete:
        assert response.text.index("event: draft") < response.text.index("event: answer")
    else:
        assert "event: error" in response.text and "event: answer" not in response.text
