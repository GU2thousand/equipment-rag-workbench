"""Verify the local course collection before and after restarting Milvus."""

import argparse
import json
from pathlib import Path

from pymilvus import DataType, MilvusClient

URI = "http://127.0.0.1:19530"
COLLECTION = "probe_v1"
ROWS = [
    {"id": 1, "text": "人工向量 A", "vector": [1.0, 0.0] + [0.0] * 6},
    {"id": 2, "text": "人工向量 B", "vector": [0.0, 1.0] + [0.0] * 6},
    {"id": 3, "text": "人工向量 C", "vector": [0.7, 0.7] + [0.0] * 6},
]


def write_probe(client):
    if not client.has_collection(COLLECTION):
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.INT64, is_primary=True)
        schema.add_field("text", DataType.VARCHAR, max_length=256)
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=8)
        index = client.prepare_index_params()
        index.add_index(field_name="vector", index_type="FLAT", metric_type="COSINE")
        client.create_collection(COLLECTION, schema=schema, index_params=index)
    result = client.upsert(COLLECTION, ROWS)
    client.flush(COLLECTION, timeout=60)
    return result["upsert_count"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("write", "read"), required=True)
    phase = parser.parse_args().phase

    client = MilvusClient(uri=URI, timeout=10)
    try:
        written = write_probe(client) if phase == "write" else 0
        client.load_collection(COLLECTION, timeout=60)
        results = client.search(
            COLLECTION,
            data=[ROWS[0]["vector"]],
            anns_field="vector",
            search_params={"metric_type": "COSINE"},
            output_fields=["text"],
            consistency_level="Strong",
            limit=3,
            timeout=30,
        )
        hits = [
            {"id": hit["id"], "text": hit["entity"]["text"], "score": hit["distance"]}
            for hit in results[0]
        ]
        expected = {row["id"]: row["text"] for row in ROWS}
        passed = (
            len(hits) == 3
            and hits[0]["id"] == ROWS[0]["id"]
            and {hit["id"]: hit["text"] for hit in hits} == expected
            and (phase == "read" or written == len(ROWS))
        )
    finally:
        client.close()

    report = {
        "phase": phase,
        "collection": COLLECTION,
        "metric": "COSINE",
        "dimension": 8,
        "written_count": written,
        "hit_count": len(hits),
        "hits": hits,
        "passed": passed,
    }
    path = Path(__file__).resolve().parents[1] / "reports" / f"milvus-probe-{phase}.json"
    path.parent.mkdir(exist_ok=True)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    path.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
