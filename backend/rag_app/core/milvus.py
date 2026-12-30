"""One opt-in Milvus collection per immutable chunk snapshot."""

from typing import Literal
from uuid import uuid4

import numpy as np
from pymilvus import DataType, MilvusClient

from .models import Chunk
from .vectors import DIMENSION

_KEY_BYTES = 1024
_INDEX = "chunk_cosine"


def fresh_collection() -> str:
    return f"civickb_{uuid4().hex}"


def _check_vectors(values: np.ndarray, shape: tuple[int, ...]) -> None:
    if (
        values.shape != shape or values.dtype != np.float32
        or not np.allclose(np.linalg.norm(values, axis=-1), 1.0, atol=1e-5)
    ):
        raise ValueError("expected normalized 1024-dimensional float32 vectors")


class MilvusStore:
    def __init__(
        self, uri: str, collection: str, *, index_type: Literal["FLAT", "HNSW"] = "FLAT",
        m: int = 16, ef_construction: int = 128, ef: int = 64, allow_create: bool = False,
    ):
        if not uri or not collection or index_type not in {"FLAT", "HNSW"}:
            raise ValueError("supply a Milvus URI, collection and FLAT or HNSW index")
        if (
            any(type(value) is not int for value in (m, ef_construction, ef))
            or not 2 <= m <= 2048 or not 1 <= ef_construction < 2**31 or not 1 <= ef < 2**31
        ):
            raise ValueError("invalid HNSW parameters")
        self.uri = uri
        self.collection = collection
        self.index_type = index_type
        self.ef = ef
        self._params = {"M": m, "efConstruction": ef_construction} if index_type == "HNSW" else {}
        self._allow_create = allow_create is True
        self._client: MilvusClient | None = None
        self._loaded = False
        self._ids: frozenset[str] = frozenset()

    def build(self, chunks: tuple[Chunk, ...], vectors: np.ndarray) -> None:
        if not self._allow_create:
            raise PermissionError("creating a new Milvus collection requires allow_create=True")
        if self._client is not None:
            raise RuntimeError("use a new collection for each snapshot")
        ids = frozenset(chunk.chunk_id for chunk in chunks)
        if not ids or len(ids) != len(chunks) or any(len(key.encode()) > _KEY_BYTES for key in ids):
            raise ValueError("expected distinct chunk IDs within the Milvus key size limit")
        _check_vectors(vectors, (len(chunks), DIMENSION))
        self._client = client = MilvusClient(uri=self.uri, timeout=5)
        try:
            if client.has_collection(self.collection, timeout=5):
                raise FileExistsError("Milvus collection already exists")
            owner = uuid4().hex
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False, description=owner)
            schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=_KEY_BYTES)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIMENSION)
            client.create_collection(self.collection, schema=schema, consistency_level="Strong", timeout=30)
            info = client.describe_collection(self.collection, timeout=5)
            if info["description"] != owner:
                raise FileExistsError("collection belongs to another writer")
            self._check_schema(info)
            for start in range(0, len(chunks), 512):
                rows = [
                    {"chunk_id": chunk.chunk_id, "vector": vectors[i].tolist()}
                    for i, chunk in enumerate(chunks[start:start + 512], start=start)
                ]
                if client.insert(self.collection, rows, timeout=30)["insert_count"] != len(rows):
                    raise RuntimeError("Milvus inserted an incomplete batch")
            client.flush(self.collection, timeout=60)
            indexes = client.prepare_index_params()
            indexes.add_index(
                field_name="vector", index_name=_INDEX, metric_type="COSINE",
                index_type=self.index_type, params=self._params,
            )
            client.create_index(self.collection, indexes, timeout=120)
            client.load_collection(self.collection, timeout=60)
            self._loaded = True
            self._check_index(client.describe_index(self.collection, _INDEX, timeout=5), len(ids))
            count, = client.query(
                self.collection, output_fields=["count(*)"], consistency_level="Strong", timeout=10,
            )
            if count["count(*)"] != len(ids):
                raise RuntimeError("Milvus row count does not match snapshot")
            self._ids = ids
        except Exception:
            self.close()
            raise

    @staticmethod
    def _check_schema(info: dict) -> None:
        fields = {field["name"]: field for field in info["fields"]}
        if (
            info["auto_id"] or info["enable_dynamic_field"]
            or fields.keys() != {"chunk_id", "vector"}
            or fields["chunk_id"]["type"] != DataType.VARCHAR
            or not fields["chunk_id"].get("is_primary")
            or int(fields["chunk_id"]["params"]["max_length"]) != _KEY_BYTES
            or fields["vector"]["type"] != DataType.FLOAT_VECTOR
            or int(fields["vector"]["params"]["dim"]) != DIMENSION
        ):
            raise RuntimeError("unexpected Milvus collection schema")

    def _check_index(self, index: dict, rows: int) -> None:
        params = index.get("params", index)
        if (
            index["index_name"] != _INDEX or index["field_name"] != "vector"
            or index["index_type"] != self.index_type or index["metric_type"] != "COSINE"
            or index["state"] != "Finished" or index["pending_index_rows"]
            or index["total_rows"] != rows or index["indexed_rows"] != rows
            or any(int(params.get(key, -1)) != value for key, value in self._params.items())
        ):
            raise RuntimeError("unexpected Milvus index configuration or state")

    def inspect(self) -> dict:
        if not self._ids:
            raise RuntimeError("no loaded snapshot")
        schema = self._client.describe_collection(self.collection, timeout=5)
        index = self._client.describe_index(self.collection, _INDEX, timeout=5)
        self._check_schema(schema)
        self._check_index(index, len(self._ids))
        return {
            "server": self._client.get_server_version(timeout=5),
            "schema": schema, "index": index, "verified_rows": len(self._ids),
            "segments": [
                {"rows": segment.num_rows, "state": segment.state_name, "index": segment.index_name,
                 "index_id": segment.index_id, "bytes": segment.mem_size}
                for segment in self._client.list_loaded_segments(self.collection, timeout=5)
            ],
        }

    def search(
        self, vector: np.ndarray, allowed_ids: tuple[str, ...], top_k: int, timeout_ms: int,
        *, ef: int | None = None,
    ) -> list[tuple[str, float]]:
        if not allowed_ids:
            return []
        if not self._ids:
            raise RuntimeError("no loaded snapshot")
        allowed = frozenset(allowed_ids)
        if not allowed <= self._ids:
            raise ValueError("authorization scope contains an unknown chunk")
        if timeout_ms <= 0:
            raise TimeoutError("vector search budget exhausted")
        if top_k < 1:
            raise ValueError("top_k must be positive")
        _check_vectors(vector, (DIMENSION,))
        limit = min(top_k, len(allowed))
        params = {}
        if self.index_type == "HNSW":
            effort = self.ef if ef is None else ef
            if type(effort) is not int or not limit <= effort < 2**31:
                raise ValueError("ef must cover the requested result count")
            params = {"ef": effort}
        hits, = self._client.search(
            self.collection, data=[vector.tolist()], anns_field="vector", limit=limit,
            filter="chunk_id in {scope}", filter_params={"scope": list(allowed_ids)},
            search_params={"metric_type": "COSINE", "params": params},
            consistency_level="Strong", timeout=timeout_ms / 1000,
        )
        rows = [(hit["chunk_id"], float(hit["distance"])) for hit in hits]
        if (
            len(rows) > limit or len({key for key, _ in rows}) != len(rows)
            or any(key not in allowed or not -1.00001 <= score <= 1.00001 for key, score in rows)
        ):
            raise RuntimeError("invalid or out-of-scope Milvus result")
        return sorted(rows, key=lambda row: (-row[1], row[0]))

    def close(self) -> None:
        if self._client is None:
            return
        client, self._client = self._client, None
        self._ids = frozenset()
        try:
            if self._loaded:
                self._loaded = False
                client.release_collection(self.collection, timeout=30)
        finally:
            client.close()
