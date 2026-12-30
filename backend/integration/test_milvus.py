import os
from contextlib import closing
from urllib.parse import urlsplit

import numpy as np
import pytest
from rag_app.core.milvus import MilvusStore, fresh_collection
from rag_app.core.models import Chunk, Document
from rag_app.core.vectors import DIMENSION


@pytest.mark.skipif(os.getenv("CIVICKB_MILVUS_WRITE") != "1", reason="creates fresh local collections")
@pytest.mark.parametrize("kind", ["FLAT", "HNSW"])
def test_milvus_filters_before_limit_and_refuses_to_reuse_names(kind):
    uri = os.environ["CIVICKB_MILVUS_TEST_URI"]
    port = urlsplit(uri).port
    if not port or uri != f"http://127.0.0.1:{port}":
        pytest.fail("use a dedicated local Milvus test port")
    name = fresh_collection()
    document = Document(
        document_id="sample", document_family_id="family", document_number="1",
        document_version="1", source_hash="a" * 64, title="合成文档",
    )
    chunks = tuple(
        Chunk(chunk_id=key, document=document, block_id=key, text=key)
        for key in ("restricted", "授权", "other")
    )
    vectors = np.eye(3, DIMENSION, dtype=np.float32)
    vectors[1, :2] = [0.8, 0.6]
    with closing(MilvusStore(uri, name, index_type=kind, allow_create=True)) as store:
        store.build(chunks, vectors)
        info = store.inspect()
        print(info)
        assert info["schema"]["collection_name"] == name
        assert info["index"]["index_type"] == kind
        assert info["index"]["metric_type"] == "COSINE"
        assert info["verified_rows"] == info["index"]["indexed_rows"] == 3
        assert sum(segment["rows"] for segment in info["segments"]) == 3
        if kind == "HNSW":
            assert int(info["index"]["M"]) == 16
            assert int(info["index"]["efConstruction"]) == 128
        query = vectors[0]
        assert store.search(query, (), 1, 300) == []
        assert store.search(query, ("授权", "other"), 1, 300) == [("授权", pytest.approx(0.8))]
        with pytest.raises(FileExistsError):
            MilvusStore(uri, name, allow_create=True).build(chunks, vectors)
        assert store.search(query, ("restricted",), 1, 300) == [("restricted", pytest.approx(1.0))]
