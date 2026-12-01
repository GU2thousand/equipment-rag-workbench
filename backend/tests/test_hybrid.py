from unittest.mock import Mock

import pytest

from rag_app.hybrid import reciprocal_rank_fusion, search_lanes
from rag_app.vectorstore import VectorStore, VectorStoreError


def hit(ident, score):
    return {"chunk_id": ident, "score": score}


def test_fusion_adds_ranks_from_two_lanes():
    rows = reciprocal_rank_fusion([hit("a", .9), hit("b", .8)], [hit("b", 18)], 2)
    assert [row["chunk_id"] for row in rows] == ["b", "a"]
    assert rows[0]["score"] == pytest.approx(1 / 62 + 1 / 61)
    assert rows[1]["score"] == pytest.approx(1 / 61)
    assert rows[1]["lanes"] == {"dense": {"rank": 1, "score": .9}}


def test_duplicate_chunk_in_one_lane_raises():
    with pytest.raises(ValueError, match="重复"):
        reciprocal_rank_fusion([hit("a", .9), hit("a", .8)], [], 2)


def test_bm25_never_calls_embedding():
    store = Mock()
    store.search_bm25.return_value = [hit("b", 18)]
    embedding = Mock()
    rows = search_lanes("bm25", "E102", 5, ["d"], store, embedding)
    store.search_bm25.assert_called_once_with("E102", 5, ["d"])
    embedding.assert_not_called()
    assert [row["chunk_id"] for row in rows] == ["b"]


def test_legacy_collection_missing_sparse_is_rejected():
    sdk = Mock()
    sdk.describe_collection.return_value = {"fields": [
        {"name": key} for key in ("chunk_id", "doc_id", "text", "source")
    ] + [{"name": "vector", "params": {"dim": 1024}}]}
    with pytest.raises(VectorStoreError, match="sparse"):
        VectorStore({}, client=sdk).search_bm25("E102", 5, ["d"])
    sdk.search.assert_not_called()


def test_rerank_sorts_by_returned_scores_and_uses_index():
    from rag_app.rerank import Reranker
    post = Mock(return_value=Mock(status_code=200, **{"json.return_value": {"output": {"results": [
        {"index": 0, "relevance_score": .2}, {"index": 1, "relevance_score": .9},
    ]}, "usage": {"total_tokens": 42}}}))
    service = Reranker({"DASHSCOPE_API_KEY": "fixture", "RERANK_URL":
                        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"}, post)
    result, usage = service.rank("query", [{"text": "a"}, {"text": "b"}])
    assert [row["text"] for row in result] == ["b", "a"]
    assert result[0]["pre_rerank_rank"] == 2 and usage == {"total_tokens": 42}


def test_rerank_missing_url_errors():
    from rag_app.rerank import RerankError, Reranker
    with pytest.raises(RerankError, match="RERANK_URL"):
        Reranker({})
