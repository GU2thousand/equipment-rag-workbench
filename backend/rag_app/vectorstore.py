import json
import os

from pymilvus import DataType, Function, FunctionType, MilvusClient

DIMENSION = 1024
HYBRID_COLLECTIONS = {"rag_chunks_r1", "rag_chunks_final", "rag_chunks_v1_vision", "rag_chunks_v2_vision", "rag_chunks_v2_full"}


class VectorStoreError(RuntimeError):
    pass


class VectorStore:
    def __init__(self, settings, client=None, *, collection=None):
        uri = settings.get("MILVUS_URI") or "http://127.0.0.1:19530"
        self.collection = collection or os.getenv("MILVUS_COLLECTION") or settings.get("MILVUS_COLLECTION") or "rag_chunks_v1"
        self.client = client if client is not None else MilvusClient(uri=uri, timeout=5)

    def has_collection(self):
        return self.client.has_collection(self.collection, timeout=5)

    def close(self):
        self.client.close()

    def require_compatible(self):
        description = self.client.describe_collection(self.collection, timeout=5)
        fields = {field["name"]: field for field in description["fields"]}
        if (fields.get("vector", {}).get("params", {}).get("dim") != DIMENSION
                or not {"chunk_id", "doc_id", "text", "source"} <= fields.keys()):
            raise VectorStoreError("现有 Milvus 集合与 1024 维索引规格不兼容")

    def require_sparse(self):
        fields = self.client.describe_collection(self.collection, timeout=5)["fields"]
        if not any(field["name"] == "sparse" for field in fields):
            raise VectorStoreError("当前集合没有 sparse 字段，混合检索需要带 BM25 稀疏索引的集合")

    def ensure_collection(self):
        if not self.client.has_collection(self.collection, timeout=5):
            schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("doc_id", DataType.VARCHAR, max_length=64)
            hybrid = self.collection in HYBRID_COLLECTIONS
            text_options = {"enable_analyzer": True, "analyzer_params": {"type": "chinese"}} if hybrid else {}
            schema.add_field("text", DataType.VARCHAR, max_length=4096, **text_options)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIMENSION)
            schema.add_field("source", DataType.JSON)
            indexes = self.client.prepare_index_params()
            indexes.add_index(field_name="vector", index_type="FLAT", metric_type="COSINE")
            if hybrid:
                schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
                schema.add_function(Function(name="bm25", function_type=FunctionType.BM25,
                                    input_field_names=["text"], output_field_names=["sparse"]))
                indexes.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25",
                                  params={"inverted_index_algo": "DAAT_MAXSCORE", "bm25_k1": 1.2, "bm25_b": 0.75})
            self.client.create_collection(self.collection, schema=schema, index_params=indexes,
                                          consistency_level="Strong", timeout=30)
        self.require_compatible()
        if self.collection in HYBRID_COLLECTIONS:
            self.require_sparse()

    def write(self, chunks, vectors):
        self.ensure_collection()
        rows = [
            {"chunk_id": chunk["chunk_id"], "doc_id": chunk["doc_id"], "text": chunk["text"],
             "vector": vector, "source": {key: chunk[key] for key in ("locator", "block_id", "char_range", "metadata") if key in chunk}}
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(rows), 100):
            batch = rows[start:start + 100]
            result = self.client.upsert(self.collection, batch, timeout=30)
            if result.get("upsert_count") != len(batch):
                raise VectorStoreError("Milvus 写入数量与片段数不一致")
        self.client.flush(self.collection, timeout=60)

    def search(self, vector, top_k, doc_ids, *, locator=None):
        if not doc_ids or not self.has_collection():
            return []
        self.require_compatible()
        return self._search(vector, top_k, doc_ids, "vector", "COSINE", locator)

    def search_bm25(self, question, top_k, doc_ids, *, locator=None):
        self.require_sparse()
        return self._search(question, top_k, doc_ids, "sparse", "BM25", locator)

    def _search(self, query, top_k, doc_ids, field, metric, locator):
        self.client.load_collection(self.collection, timeout=30)
        predicate = f"doc_id in {json.dumps(doc_ids)}"
        for key, value in (locator or {}).items():
            if key not in {"slide", "page_number"} or type(value) is not int or value < 1:
                raise VectorStoreError("来源定位无效")
            predicate += f' and source["locator"]["{key}"] == {value}'
        rows, = self.client.search(
            self.collection, data=[query], anns_field=field, limit=top_k,
            filter=predicate, output_fields=["doc_id", "text", "source"],
            search_params={"metric_type": metric}, consistency_level="Strong", timeout=20,
        )
        return [{"chunk_id": row["chunk_id"], "score": row["distance"],
                 "doc_id": row["entity"]["doc_id"], "text": row["entity"]["text"],
                 "locator": row["entity"]["source"]["locator"],
                 "block_id": row["entity"]["source"].get("block_id"),
                 **({"metadata": row["entity"]["source"]["metadata"]}
                    if "metadata" in row["entity"]["source"] else {})} for row in rows]

    def status(self):
        exists = self.client.has_collection(self.collection, timeout=5)
        count = 0
        if exists:
            self.require_compatible()
            self.client.load_collection(self.collection, timeout=10)
            count = self.client.query(self.collection, output_fields=["count(*)"],
                                      consistency_level="Strong", timeout=5)[0]["count(*)"]
        return {"reachable": True, "collection_exists": exists, "count": count, "collection": self.collection}
