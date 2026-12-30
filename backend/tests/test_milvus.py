from unittest.mock import Mock

import numpy as np
import pytest
from pymilvus import DataType, MilvusClient
from rag_app.core.milvus import MilvusStore, fresh_collection
from rag_app.core.models import Chunk, Document
from rag_app.core.vectors import DIMENSION

URI = "http://127.0.0.1:29539"
DOCUMENT = Document(
    document_id="sample", document_family_id="family", document_number="1",
    document_version="1", source_hash="a" * 64, title="合成文档",
)
CHUNKS = tuple(
    Chunk(chunk_id=key, document=DOCUMENT, block_id=key, text="测试内容")
    for key in ("secret", "公开", "visible")
)
VECTORS = np.eye(len(CHUNKS), DIMENSION, dtype=np.float32)


@pytest.fixture
def client(monkeypatch):
    fake = Mock(spec=MilvusClient)
    monkeypatch.setattr("rag_app.core.milvus.MilvusClient", lambda **kwargs: fake)
    fake.has_collection.return_value = False
    fake.describe_collection.return_value = {
        "auto_id": False, "enable_dynamic_field": False,
        "fields": [
            {"name": "chunk_id", "is_primary": True, "type": DataType.VARCHAR,
             "params": {"max_length": 1024}},
            {"name": "vector", "type": DataType.FLOAT_VECTOR, "params": {"dim": DIMENSION}},
        ],
    }

    def create_schema(**kwargs):
        fake.describe_collection.return_value["description"] = kwargs["description"]
        return MilvusClient.create_schema(**kwargs)

    fake.create_schema.side_effect = create_schema
    fake.describe_index.return_value = {
        "index_name": "chunk_cosine", "field_name": "vector", "metric_type": "COSINE",
        "index_type": "HNSW", "M": "16", "efConstruction": "128", "state": "Finished",
        "pending_index_rows": 0, "indexed_rows": 3, "total_rows": 3,
    }
    fake.insert.return_value = {"insert_count": 3}
    fake.query.return_value = [{"count(*)": 3}]
    return fake


@pytest.fixture
def store():
    return MilvusStore(URI, fresh_collection(), index_type="HNSW", allow_create=True)


def test_opt_in_and_existing_collection_protection(client, store):
    with pytest.raises(PermissionError):
        MilvusStore(URI, fresh_collection()).build(CHUNKS, VECTORS)
    client.has_collection.assert_not_called()
    client.has_collection.return_value = True
    with pytest.raises(FileExistsError):
        store.build(CHUNKS, VECTORS)
    client.create_collection.assert_not_called()
    client.insert.assert_not_called()
    client.release_collection.assert_not_called()


def test_other_writer_claimed_name_since_existence_check(client, store):
    client.create_schema.side_effect = None
    client.describe_collection.return_value["description"] = "another writer"
    with pytest.raises(FileExistsError):
        store.build(CHUNKS, VECTORS)
    client.insert.assert_not_called()
    client.create_index.assert_not_called()
    client.release_collection.assert_not_called()


def test_invalid_input_never_writes(client, store):
    for bad in (VECTORS[:, :-1], VECTORS[:2], np.zeros_like(VECTORS), VECTORS * np.nan):
        with pytest.raises(ValueError):
            store.build(CHUNKS, bad)
    with pytest.raises(ValueError):
        store.build((CHUNKS[0],) * 3, VECTORS)
    client.create_collection.assert_not_called()


def test_bad_schema_or_partial_write_never_becomes_searchable(client, store):
    client.describe_collection.return_value["fields"][1]["params"]["dim"] = 768
    with pytest.raises(RuntimeError):
        store.build(CHUNKS, VECTORS)
    client.insert.assert_not_called()
    client.describe_collection.return_value["fields"][1]["params"]["dim"] = DIMENSION
    client.insert.return_value = {"insert_count": 2}
    with pytest.raises(RuntimeError):
        store.build(CHUNKS, VECTORS)
    client.create_index.assert_not_called()
    with pytest.raises(RuntimeError):
        store.search(VECTORS[0], ("visible",), 1, 300)


@pytest.mark.parametrize("bad", [
    {"M": "32"}, {"efConstruction": "12"}, {"metric_type": "L2"}, {"index_type": "FLAT"},
    {"state": "InProgress"}, {"indexed_rows": 2}, {"pending_index_rows": 1},
])
def test_check_actual_index_metadata(client, store, bad):
    client.describe_index.return_value.update(bad)
    with pytest.raises(RuntimeError):
        store.build(CHUNKS, VECTORS)
    client.release_collection.assert_called_once()
    client.drop_collection.assert_not_called()


def test_filtered_search_sends_parameters_and_no_body(client, store):
    store.build(CHUNKS, VECTORS)
    assert all(set(row) == {"chunk_id", "vector"} for row in client.insert.call_args.args[1])
    client.search.return_value = [[
        {"chunk_id": "公开", "distance": 0.6}, {"chunk_id": "visible", "distance": 0.6},
    ]]
    assert store.search(VECTORS[0], ("公开", "visible"), 2, 137) == [("visible", 0.6), ("公开", 0.6)]
    request = client.search.call_args.kwargs
    assert request["filter"] == "chunk_id in {scope}"
    assert request["filter_params"] == {"scope": ["公开", "visible"]}
    assert request["search_params"] == {"metric_type": "COSINE", "params": {"ef": 64}}
    assert request["timeout"] == pytest.approx(0.137)
    store.close()
    client.release_collection.assert_called_once()
    client.drop_collection.assert_not_called()


def test_empty_invalid_and_timed_out_scopes_do_not_send_queries(client, store):
    store.build(CHUNKS, VECTORS)
    assert store.search(VECTORS[1], (), 1, 300) == []
    with pytest.raises(ValueError):
        store.search(VECTORS[1], ('"] or true',), 1, 300)
    with pytest.raises(TimeoutError):
        store.search(VECTORS[1], ("visible",), 1, 0)
    with pytest.raises(ValueError):
        store.search(VECTORS[1], ("visible", "公开"), 2, 300, ef=1)
    client.search.assert_not_called()


@pytest.mark.parametrize("bad_id, score", [("secret", 1.0), ("visible", float("nan")), ("visible", 2.0)])
def test_bad_server_hit_invalidates_whole_lane(client, store, bad_id, score):
    store.build(CHUNKS, VECTORS)
    client.search.return_value = [[{"chunk_id": bad_id, "distance": score}]]
    with pytest.raises(RuntimeError):
        store.search(VECTORS[1], ("visible",), 1, 300)


@pytest.mark.parametrize("options", [
    {"index_type": "AUTOINDEX"}, {"m": 1}, {"m": 16.5}, {"ef": 0}, {"ef_construction": 0},
])
def test_invalid_index_parameters_fail_before_connection(options):
    with pytest.raises(ValueError):
        MilvusStore(URI, fresh_collection(), **options)
