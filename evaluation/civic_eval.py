"""Offline CivicKB experiment entry point. See docs/experiments.md."""

import argparse
import gzip
import json
import math
import platform
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from itertools import combinations
from pathlib import Path
from time import perf_counter_ns

from rag_app.core.corpus import build_corpus, demo_calendar
from rag_app.core.models import Options, Parsed, Query, Result
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench
from rag_app.core.retrieval import LocalRanker
from rag_app.core.vectors import LocalEmbedder

from .civic_cases import FROZEN_HASHES, build_cases, freeze_hashes
from .civic_scoring import paired, score, summarize
from .civic_stages import COUNTS, DAY, TEST_REFUSALS, THRESHOLDS, development, stages


def _json(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()


def _digest(value) -> str:
    return sha256(_json(value)).hexdigest()


def _write(path: Path, value) -> None:
    with path.open("xb") as stream:
        stream.write(_json(value) + b"\n")


def _read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def _file_sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _ms(start: int) -> float:
    return (perf_counter_ns() - start) / 1_000_000


def _protocol() -> dict:
    root = Path(__file__).resolve().parents[1]
    modules = {
        "evaluation": "__init__ civic_eval civic_stages civic_scoring civic_cases corpus_questions corpus_development corpus_heldout",
        "backend/rag_app/parsers": "csv_parser",
        "backend/rag_app": "__init__ embedding hybrid indexing ledger rerank source_claims source_audit vectorstore",
        "backend/rag_app/core": (
            "__init__ answer calculations chunking claims corpus corpus_formats corpus_programs dictionaries "
            "eligibility equipment models office parsing pipeline procedures provider query retrieval selection tables vectors"
        ),
    }
    sources = {path: _file_sha(root / path) for path in ("backend/pyproject.toml", "backend/uv.lock")}
    for folder, names in modules.items():
        for name in names.split():
            path = f"{folder}/{name}.py"
            sources[path] = _file_sha(root / path)
    packages = (
        "numpy", "pydantic", "pdfplumber", "openpyxl", "reportlab", "lxml", "python-docx", "python-pptx",
        "httpx", "pymilvus", "pdfminer.six", "pypdfium2", "Pillow", "pydantic-core", "pypdf", "fastapi", "python-dotenv",
    )
    policy = {
        "day": DAY.isoformat(), "actor": "anonymous", "domain": "civic", "attempts": 1,
        "generator": "extractive-v1", "embedding": LocalEmbedder.model, "dimension": LocalEmbedder.dimension,
        "ranker": LocalRanker.model, "live_providers": False, "ttft_ms": None, "token_usage": None,
        "thresholds": list(THRESHOLDS), "counts": COUNTS, "expected_test_refusals": TEST_REFUSALS,
        "percentile": "nearest_rank_all_attempts", "scorer_sha256": sources["evaluation/civic_scoring.py"],
    }
    return {
        "sources": sources, "code_sha256": _digest(sources), "policy": policy, "policy_sha256": _digest(policy),
        "frozen_sha256": FROZEN_HASHES, "python": platform.python_version(),
        "dependencies": {name: version(name) for name in packages},
    }


def _prediction(result: Result) -> dict:
    retrieval = result.retrieval
    context = [
        {
            "citation_id": item.citation_id, "chunk_id": item.chunk.chunk_id,
            "document_id": item.chunk.document.document_id, "source_reference": item.chunk.document.source_reference,
            "locator": item.chunk.locator.model_dump(mode="json", exclude_none=True),
            "parent_id": item.chunk.parent_id, "members": [child.chunk_id for child in item.members],
            "chars": len(item.text), "text_sha256": sha256(item.text.encode()).hexdigest(),
        }
        for item in retrieval.context
    ]
    return {
        **result.model_dump(mode="json", exclude={"retrieval"}, exclude_none=True),
        "trace": retrieval.trace, "context": context, "degraded": list(retrieval.degraded),
        "retrieval_error": retrieval.error, "candidate_ids": [hit.chunk.chunk_id for hit in retrieval.candidates],
    }


def _invoke(workbench: Workbench, question: object) -> tuple[Result | None, dict]:
    text = question if isinstance(question, str) else None
    error = category = None
    start = perf_counter_ns()
    try:
        result = workbench.ask(Query(question=text))
    except Exception as exc:
        error = type(exc).__name__
        category = "io" if isinstance(exc, OSError) else "unexpected"
        result = None
    elapsed = _ms(start)
    context_chars = sum(len(item.text) for item in result.retrieval.context) if result else None
    return result, {
        "question": text, "elapsed_ms": elapsed, "ttft_ms": None,
        "exception": error, "exception_category": category,
        "usage": {
            "question_chars": len(text) if text is not None else None, "input_chars": context_chars,
            "output_chars": len(result.answer.answer) if result else None,
            "token_usage": None, "cost_usd": 0,
        },
        "prediction": _prediction(result) if result else None,
    }


def _measurements(rows: list[dict]) -> dict:
    elapsed = sorted(row["elapsed_ms"] for row in rows)
    predictions = [r["prediction"] for r in rows if r["prediction"]]
    return {
        "attempts": len(rows), "returned": len(predictions),
        "timing": {
            "p50_ms": elapsed[math.ceil(len(rows) * 0.50) - 1],
            "p95_ms": elapsed[math.ceil(len(rows) * 0.95) - 1],
            "sum_ms": sum(elapsed), "ttft_ms": None,
        },
        "usage": {
            **{key: sum(r["usage"][key] or 0 for r in rows)
               for key in ("question_chars", "input_chars", "output_chars", "cost_usd")},
            "token_usage": None, "missing_char_counts": len(rows) - len(predictions),
        },
        "expected": Counter(row["expected_behavior"] for row in rows),
        "statuses": Counter(row["status"] for row in rows),
        "restricted_results": sum(row["restricted_result"] for row in rows),
        "reasons": Counter(row["reason_code"] for row in rows),
        "failures": Counter(key for row in rows for key in row["failures"]),
        "exceptions": Counter(row["exception"] for row in rows if row["exception"]),
        "degraded": Counter(key for p in predictions for key in p["degraded"]),
        "lane_nonempty": {
            lane: sum(bool(p["trace"].get(lane)) for p in predictions)
            for lane in ("dense", "bm25", "fused", "reranked")
        },
        "context_sizes": Counter(len(p["context"]) for p in predictions),
        "cache": Counter(p["cache_status"] for p in predictions),
        "verified": sum(p["answer"]["verified"] for p in predictions),
    }


def run_stage(path: Path, options: Options, parsed: tuple[Parsed, ...], cases: list[dict]) -> tuple[dict, list]:
    started = _now()
    index_start = perf_counter_ns()
    engine = Workbench(parsed, options=options, today=DAY, calendar=demo_calendar())
    index_ms = _ms(index_start)
    index = {chunk.chunk_id: chunk for chunk in engine.chunks}
    restricted = {p.document.document_id for p in parsed if p.document.visibility == "restricted"}
    config = options.model_dump(mode="json")
    config_sha = _digest(config)
    rows = []
    with gzip.GzipFile(filename=path, mode="xb", mtime=0) as output:
        for number, case in enumerate(cases, 1):
            result, record = _invoke(engine, case.get("question"))
            returned = set()
            if result:
                returned.update(h.chunk.document.document_id for h in result.retrieval.candidates)
                returned.update(e.chunk.document.document_id for e in result.retrieval.context)
                returned.update(c.document.document_id for e in result.retrieval.context for c in e.members)
                returned.update(c.document_id for c in result.answer.claims)
            row = {
                **record, **score(case, result, chunks=index), "sequence": number, "options_sha256": config_sha,
                "restricted_result": not restricted.isdisjoint(returned),
            }
            output.write(_json(row) + b"\n")
            rows.append(row)
    summary = {
        **summarize(rows), **_measurements(rows),
        "index_ms": index_ms, "chunks": len(index), "started_at": started, "finished_at": _now(),
        "options": config, "options_sha256": config_sha, "rows_sha256": _file_sha(path),
    }
    return summary, [{key: row[key] for key in ("case_id", "case_hash", "scoring_method", "correct")} for row in rows]


def _publication(path: Path) -> list[dict]:
    anonymized = []
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            metrics = summarize([row])["retrieval"]["final"]
            anonymized.append({
                "case_id": f"{row['sequence']:04d}", "status": row["state"],
                "metrics": {
                    "recall5": metrics["recall@5"]["value"], "mrr5": metrics["mrr@5"]["value"],
                    "latency_ms": row["elapsed_ms"],
                },
            })
    return anonymized


def _lock(dev: Path, threshold: float, protocol: dict) -> dict:
    manifest = _read(dev / "manifest.json")
    arms = development()
    if (
        manifest["split"] != "dev" or manifest["smoke"] or manifest["cases"] != COUNTS["dev"]
        or manifest["protocol"] != protocol or manifest["order"] != list(arms)
        or manifest["cases_sha256"] != FROZEN_HASHES["dev"]
        or manifest["publication_sha256"] != _file_sha(dev / "publication.json")
        or manifest["cases_file_sha256"] != _file_sha(dev / "cases.json")
        or manifest["summary_sha256"] != _file_sha(dev / "summary.json")
    ):
        raise ValueError("requires a complete development run with matching inputs and code")
    reports = _read(dev / "summary.json")["stages"]
    for name, arm in arms.items():
        report = reports[name]
        if (
            report["options"] != arm.model_dump(mode="json")
            or report["attempts"] != COUNTS["dev"] or report["total"] != COUNTS["dev"]
            or report["rows_sha256"] != _file_sha(dev / f"{name}.jsonl.gz")
        ):
            raise ValueError(f"development evidence mismatch for {name}")
    selected = stages(threshold)
    by_config = {options: name for name, options in arms.items()}
    return {
        "threshold": threshold, "dev_manifest_sha256": _digest(manifest),
        "dev_arms": {name: by_config[config] for name, config in selected.items()},
        "stages": {name: config.model_dump(mode="json") for name, config in selected.items()},
        "protocol_sha256": _digest(protocol),
    }


def _measure(
    out: Path, split: str, protocol: dict, *, lock: Path | None = None, limit: int | None = None,
) -> None:
    started = _now()
    frozen = None
    if split == "test":
        if not lock or lock.name != "freeze.json" or limit is not None:
            raise ValueError("test requires a complete development freeze")
        frozen = _read(lock)
        if frozen != _lock(lock.parent, frozen["threshold"], protocol):
            raise ValueError("development freeze mismatch")
        if (lock.parent / "test-started.json").exists():
            raise ValueError("test already started for this development run")
        arms = stages(frozen["threshold"])
    else:
        arms = development()
    out.mkdir(mode=0o700, parents=True)
    start = perf_counter_ns()
    corpus = out / "corpus"
    docs = build_corpus(corpus)
    if freeze_hashes(docs, [])["corpus"] != FROZEN_HASHES["corpus"]:
        raise ValueError("corpus does not match the registered snapshot")
    corpus_ms = _ms(start)
    start = perf_counter_ns()
    parsed = tuple(parse_document(d, (corpus / d.filename).read_bytes(), retries=0) for d in docs)
    parse_ms = _ms(start)
    cases = sorted(build_cases(docs, split=split), key=lambda case: case["case_id"])
    if len(cases) != COUNTS[split] or freeze_hashes(docs, cases)[split] != FROZEN_HASHES[split]:
        raise ValueError("question split does not match the registration")
    if split == "test" and sum(c["expected_behavior"] == "refused" for c in cases) != TEST_REFUSALS:
        raise ValueError("unexpected number of refusal cases")
    cases = cases[:limit]
    manifest = {
        "split": split, "smoke": limit is not None, "cases": len(cases), "cases_sha256": _digest(cases),
        "started_at": started, "order": list(arms), "protocol": protocol,
        "system": platform.system(), "machine": platform.machine(),
        "documents": len(docs), "needs_review": [p.document.document_id for p in parsed if p.needs_review],
        "corpus_ms": corpus_ms, "parse_ms": parse_ms, "planned_attempts": len(arms) * len(cases),
        "freeze_sha256": _digest(frozen) if lock else None,
        "options_sha256": _digest({key: value.model_dump(mode="json") for key, value in arms.items()}),
    }
    _write(out / "plan.json", manifest)
    if lock:
        _write(lock.parent / "test-started.json", {"started_at": started, "plan_sha256": _digest(manifest)})
    reports, outcomes = {}, {}
    for name, options in arms.items():
        report, rows = run_stage(out / f"{name}.jsonl.gz", options, parsed, cases)
        reports[name], outcomes[name] = report, rows
        counts = {k: report[k] for k in ("attempts", "pass", "fail", "error", "pending")}
        print(json.dumps({"stage": name, **counts}), flush=True)
    if _protocol() != protocol:
        raise ValueError("experiment code or dependency versions changed during the run")
    comparisons = {
        f"{a}->{b}": paired(outcomes[a], outcomes[b])
        for a, b in combinations(arms, 2)
    }
    _write(out / "cases.json", cases)
    _write(out / "summary.json", {"stages": reports, "paired": comparisons})
    _write(out / "publication.json", {
        name: _publication(out / f"{name}.jsonl.gz") for name in stages(0.0)
    })
    _write(out / "manifest.json", {
        **manifest, "finished_at": _now(), "attempts": sum(r["attempts"] for r in reports.values()),
        "publication_sha256": _file_sha(out / "publication.json"),
        "cases_file_sha256": _file_sha(out / "cases.json"), "summary_sha256": _file_sha(out / "summary.json"),
    })


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    dev = commands.add_parser("dev", help="run the development comparisons", allow_abbrev=False)
    dev.add_argument("--out", type=Path, required=True)
    dev.add_argument("--limit", type=int, help="smoke only, first N development questions")
    freeze = commands.add_parser("freeze", help="freeze a threshold after development", allow_abbrev=False)
    freeze.add_argument("--dev", type=Path, required=True)
    freeze.add_argument("--threshold", type=float, required=True, choices=THRESHOLDS)
    test = commands.add_parser("test", help="run all five locked stages once", allow_abbrev=False)
    test.add_argument("--out", type=Path, required=True)
    test.add_argument("--lock", type=Path, required=True)
    test.add_argument("--confirm-test", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        protocol = _protocol()
        if args.command == "dev":
            if args.limit is not None and not 0 < args.limit < COUNTS["dev"]:
                parser.error("--limit requires a proper nonempty development subset")
            _measure(args.out, "dev", protocol, limit=args.limit)
        elif args.command == "freeze":
            frozen = _lock(args.dev, args.threshold, protocol)
            _write(args.dev / "freeze.json", frozen)
            print(json.dumps(frozen["dev_arms"]))
        else:
            _measure(args.out, "test", protocol, lock=args.lock)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
