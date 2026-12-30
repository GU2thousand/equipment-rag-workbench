"""Compare filtered FLAT and HNSW on two new local Milvus collections."""

import argparse
import cProfile
import hashlib
import json
import os
import pstats
from contextlib import ExitStack, closing
from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.parse import urlsplit

import numpy as np
import pymilvus
from rag_app.core.milvus import MilvusStore, fresh_collection
from rag_app.core.models import Chunk, Document
from rag_app.core.vectors import DIMENSION

SEED, COUNT, PILOT, QUERIES = 20261230, 2304, 12, 36
K, ROUNDS, TIMEOUT_MS = 10, 6, 300
EFFORTS = (16, 32, 64, 128, 256, 512)
TARGET = 0.95


def fixture():
    rng = np.random.default_rng(SEED)
    raw = rng.standard_normal((COUNT + PILOT + QUERIES, DIMENSION), dtype=np.float32)
    raw /= np.linalg.norm(raw, axis=1, keepdims=True)
    if len({row.tobytes() for row in raw}) != len(raw):
        raise ValueError("duplicate synthetic vector")
    document = Document(
        document_id="fixture", document_family_id="fixture", document_number="1",
        document_version="1", source_hash=hashlib.sha256(raw[:COUNT]).hexdigest(), title="合成向量",
    )
    chunks = tuple(
        Chunk(chunk_id=f"c{i:04}", document=document, block_id=f"b{i}", text=f"样本 {i}")
        for i in range(COUNT)
    )
    scopes = [
        tuple(chunk.chunk_id for i, chunk in enumerate(chunks) if i % 8 != group)
        for group in range(8)
    ]
    return chunks, raw[:COUNT], raw[COUNT:], scopes


def summary(values):
    return {"median": median(values), "min": min(values), "max": max(values)}


def compare(uri, report):
    chunks, data, queries, scopes = fixture()
    report.update(
        seed=SEED, rows=COUNT, dimensions=DIMENSION, pilot_queries=PILOT, queries=QUERIES,
        top_k=K, rounds=ROUNDS, timeout_ms=TIMEOUT_MS, pymilvus=pymilvus.__version__,
        numpy=np.__version__, cpus=os.cpu_count(), load=os.getloadavg(),
        vectors_sha256=chunks[0].document.source_hash, queries_sha256=hashlib.sha256(queries).hexdigest(),
        scope="exclude row i when i % 8 == query % 8", allowed_per_query=len(scopes[0]),
        indexes={}, pilot={}, calls=[], errors=[],
    )
    scores = queries @ data.T
    expected = []
    for q, row in enumerate(scores):
        eligible = np.where(np.arange(COUNT) % 8 == q % 8, -np.inf, row)
        expected.append([chunks[i].chunk_id for i in np.argsort(-eligible)[:K]])
    offsets = {chunk.chunk_id: i for i, chunk in enumerate(chunks)}

    def run(store, q, phase, ef=None):
        start = perf_counter()
        try:
            hits = store.search(queries[q], scopes[q % 8], K, TIMEOUT_MS, ef=ef)
        except Exception as exc:
            report["errors"].append({"phase": phase, "query": q, "type": type(exc).__name__})
            raise
        elapsed = (perf_counter() - start) * 1000
        ids = [key for key, _ in hits]
        diffs = [abs(score - float(scores[q, offsets[key]])) for key, score in hits]
        call = {
            "phase": phase, "query": q, "index": store.index_type, "ef": ef, "ms": elapsed,
            "hits": [{"rank": i, "id": key, "score": score} for i, (key, score) in enumerate(hits, 1)],
            "max_score_error": max(diffs, default=None),
        }
        report["calls"].append(call)
        if len(ids) != K or max(diffs) > 1e-5 or (ef is None and ids != expected[q]):
            raise ValueError("invalid returned count, cosine score or FLAT rank")
        return ids

    with ExitStack() as stack:
        stores = {}
        for kind in ("FLAT", "HNSW"):
            store = MilvusStore(uri, fresh_collection(), index_type=kind, allow_create=True)
            stores[kind] = stack.enter_context(closing(store))
            report["indexes"][kind] = {"collection": store.collection}
            start = perf_counter()
            store.build(chunks, data)
            report["indexes"][kind].update(build_ms=(perf_counter() - start) * 1000, **store.inspect())
        flat, hnsw = stores.values()
        pilot = [run(flat, q, "pilot") for q in range(PILOT)]
        for ef in EFFORTS:
            matched = sum(
                len(set(run(hnsw, q, "pilot", ef)) & set(pilot[q])) for q in range(PILOT)
            )
            report["pilot"][ef] = matched / (PILOT * K)
        effort = next((ef for ef in EFFORTS if report["pilot"][ef] >= TARGET), EFFORTS[-1])
        report.update(ef=effort, pilot_target=TARGET, target_met=report["pilot"][effort] >= TARGET)

        rounds = []
        for r in range(ROUNDS):
            matches, top1, shift = 0, 0, 0
            for q in range(PILOT, PILOT + QUERIES):
                pair = [(flat, None), (hnsw, effort)]
                if (q + r) % 2:
                    pair.reverse()
                result = {s.index_type: run(s, q, r, e) for s, e in pair}
                baseline, approx = result["FLAT"], result["HNSW"]
                common = set(baseline) & set(approx)
                top1 += baseline[0] == approx[0]
                matches += len(common)
                shift += sum(abs(baseline.index(key) - approx.index(key)) for key in common)
            stats = {
                "round": r, "top1_matches": top1, "overlap": matches,
                "recall_at_10": matches / (K * QUERIES),
                "mean_abs_rank_change_on_overlap": shift / matches if matches else None,
            }
            for kind in stores:
                ms = [c["ms"] for c in report["calls"] if c["phase"] == r and c["index"] == kind]
                stats[kind] = {"p50_ms": median(ms), "p95_ms": float(np.percentile(ms, 95))}
            rounds.append(stats)
        report["per_round"] = rounds
        report["latency_ms"] = {
            kind: {key: summary([r[kind][key] for r in rounds]) for key in ("p50_ms", "p95_ms")}
            for kind in stores
        }
        report["recall_at_10"] = summary([r["recall_at_10"] for r in rounds])
        report["max_score_error"] = max(c["max_score_error"] for c in report["calls"])
        report["measured_calls"] = sum(isinstance(c["phase"], int) for c in report["calls"])
        report["profile"] = {}
        for store, ef in [(flat, None), (hnsw, effort)]:
            profiler = cProfile.Profile()
            with profiler:
                for q in range(PILOT):
                    run(store, q, "profile", ef)
            stats = pstats.Stats(profiler).strip_dirs()
            report["profile"][store.index_type] = {
                "seconds": stats.total_tt,
                "top_self_seconds": [
                    {"source": f"{path}:{line}", "function": name, "self": values[2]}
                    for (path, line, name), values in sorted(
                        stats.stats.items(), key=lambda item: -item[1][2],
                    )[:6]
                ],
            }
    report["released"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", required=True, help="explicit local HTTP URI with port")
    parser.add_argument("--allow-create", action="store_true", help="write two new collections")
    parser.add_argument("--output", type=Path, required=True, help="new JSON file")
    args = parser.parse_args()
    addr = urlsplit(args.uri)
    if not args.allow_create or addr.hostname != "127.0.0.1" or not addr.port or addr.username:
        parser.error("--allow-create and a 127.0.0.1 URI with a port are required")
    if args.uri != f"http://127.0.0.1:{addr.port}":
        parser.error("use http://127.0.0.1:PORT")
    report = {"passed": False}
    with args.output.open("x", encoding="utf-8") as output:
        try:
            compare(args.uri, report)
            report["passed"] = True
        except Exception as exc:
            report["failure"] = type(exc).__name__
            raise
        finally:
            json.dump(report, output, ensure_ascii=False, allow_nan=False)
    print(json.dumps({k: v for k, v in report.items() if k != "calls"}, indent=2))


if __name__ == "__main__":
    main()
