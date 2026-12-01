from rag_app.indexing import chunk_blocks


def sample_block(text):
    return {"doc_id": "d1", "block_id": "b1", "locator": {"row": 4}, "text": text}


def test_650_characters_produce_two_overlapping_chunks():
    text = "甲" * 500 + "乙" * 100 + "丙" * 50
    first, second = chunk_blocks([sample_block(text)])
    assert first["char_range"] == [0, 600]
    assert second["char_range"] == [500, 650]
    assert first["text"][-100:] == second["text"][:100]
    assert first["locator"] == second["locator"] == {"row": 4}
    assert first["chunk_id"] != second["chunk_id"]


def test_blank_block_does_not_create_chunks():
    assert chunk_blocks([sample_block(" \n ")]) == []


from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from rag_app.embedding import Embedder, EmbeddingError
from rag_app.main import create_app
from rag_app.vectorstore import VectorStore, VectorStoreError


def embedder(tmp_path, post):
    return Embedder({"DASHSCOPE_API_KEY": "fixture",
                     "BAILIAN_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1"},
                    tmp_path, post=post)


def test_embedding_batches_and_reorders(tmp_path):
    def post(_url, **kwargs):
        texts = kwargs["json"]["input"]
        return Mock(status_code=200, **{"json.return_value": {"data": [
            {"index": i, "embedding": [float(int(texts[i]) + 1)] + [0.0] * 1023}
            for i in reversed(range(len(texts)))
        ]}})
    sender = Mock(side_effect=post)
    engine = embedder(tmp_path, sender)
    texts = list(map(str, range(12)))
    assert [row[0] for row in engine.embed(texts)] == list(range(1, 13))
    assert [len(call.kwargs["json"]["input"]) for call in sender.call_args_list] == [10, 2]
    assert [row[0] for row in engine.embed(texts)] == list(range(1, 13))
    assert sender.call_count == 2


def test_missing_key_is_configuration_error(tmp_path):
    with pytest.raises(EmbeddingError, match="缺少百炼 API Key"):
        Embedder({}, tmp_path)


def test_partial_invalid_embedding_never_writes_vectors(tmp_path):
    response = Mock(status_code=200, **{"json.return_value": {"data": [
        {"index": 0, "embedding": [1.0] * 1024}, {"index": 1, "embedding": [1.0] * 1023},
    ]}})
    store = Mock()
    engine = embedder(tmp_path / "cache", Mock(return_value=response))
    with TestClient(create_app(tmp_path, embedding_factory=lambda: engine,
                               vectorstore_factory=store)) as client:
        upload = client.post("/api/documents", files={"file": ("test.csv", b"id\none\ntwo\n")})
        doc_id = upload.json()["doc_id"]
        assert client.post(f"/api/documents/{doc_id}/parse").status_code == 202
        assert client.post(f"/api/documents/{doc_id}/index").status_code == 202
        document, = client.get("/api/documents").json()
        assert document["status"] == "failed" and document["stage"] == "index"
        assert "1024" in document["error"]
        assert client.post("/api/retrieve", json={"question": "one"}).json()["candidates"] == []
    store.assert_not_called()


def test_incompatible_collection_is_preserved():
    client = Mock()
    client.has_collection.return_value = True
    client.describe_collection.return_value = {"fields": [{"name": "vector", "params": {"dim": 768}}]}
    with pytest.raises(VectorStoreError, match="1024"):
        VectorStore({}, client=client).ensure_collection()
    client.drop_collection.assert_not_called()
    client.create_collection.assert_not_called()


def test_retrieve_validation(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/retrieve", json={"question": "  "}).status_code == 400
        assert client.post("/api/retrieve", json={"question": "test", "top_k": 60}).status_code == 422


def test_search_reads_named_milvus_primary_key():
    client = Mock()
    client.has_collection.return_value = True
    client.describe_collection.return_value = {"fields": [
        {"name": name} for name in ("chunk_id", "doc_id", "text", "source")
    ] + [{"name": "vector", "params": {"dim": 1024}}]}
    client.search.return_value = [[{
        "chunk_id": "abc", "distance": 0.91,
        "entity": {"doc_id": "d1", "text": "example", "source": {"locator": {"row": 4}}},
    }]]
    assert VectorStore({}, client=client).search([1.0], 5, ["d1"]) == [
        {"chunk_id": "abc", "score": 0.91, "doc_id": "d1",
         "text": "example", "locator": {"row": 4}, "block_id": None},
    ]
