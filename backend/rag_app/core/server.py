"""Local, synthetic CivicKB demo. No servers or providers start at import time."""

import argparse
import json
import logging
import math
import os
import re
import sys
from collections import Counter
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

import uvicorn
from fastapi import FastAPI
from psycopg import Error as PostgresError
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import BaseModel, ConfigDict, Field

from .cache import CivicCache
from .models import Parsed, Principal
from .postgres import PostgresStore

_LOCAL = {"127.0.0.1": "127.0.0.1", "::1": "::1", "localhost": "127.0.0.1"}
_STAGES = ("S0", "S1", "S2", "S3", "S4")
_SIZE = {"dev": 80, "test": 160}
_APPROVED = "approved-evaluation.json"
_ACTORS = {
    "CIVIC_STAFF_TOKEN": Principal(
        user_id="demo-staff",
        roles=("staff",),
        regions=("杉浦县",),
        departments=("便民中心",),
    ),
    "CIVIC_PUBLISH_TOKEN": Principal(
        user_id="demo-publisher",
        roles=("staff", "publisher", "admin"),
        regions=("云溪区", "石桥区", "杉浦县", "市级", ""),
        departments=("便民中心",),
    ),
}


class DemoError(Exception):
    """An operator-facing message without connection strings or source content."""


_Digest = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class _Manifest(BaseModel):
    model_config = ConfigDict(strict=True)
    split: Literal["dev", "test"]
    smoke: bool
    cases: int
    summary_sha256: _Digest
    publication_sha256: _Digest
    freeze_sha256: _Digest | None = None


class _Metrics(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    recall5: float | None = Field(ge=0, le=1)
    mrr5: float | None = Field(ge=0, le=1)
    latency_ms: float = Field(ge=0)


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    case_id: str = Field(pattern=r"^[0-9]{4}$")
    status: Literal["pass", "fail", "error", "pending"]
    metrics: _Metrics


class _DemoLog(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        if record.name in ("rag_app.core.postgres", "rag_app.core.api"):
            details = {
                k: record.__dict__[k]
                for k in ("duration_ms", "request_id")
                if k in record.__dict__
            }
            return json.dumps({"event": record.getMessage(), **details})
        return super().format(record)


def _tokens() -> dict[str, Principal]:
    tokens = {}
    for name, actor in _ACTORS.items():
        token = os.environ.get(name)
        if token is None:
            continue
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) or token in tokens:
            raise DemoError(
                "Set distinct, nonempty bearer tokens for each enabled role."
            )
        tokens[token] = actor
    return tokens


def _store() -> PostgresStore | None:
    dsn = os.environ.get("CIVIC_PG_DSN")
    if dsn is None:
        if "CIVIC_PG_SCHEMA" in os.environ:
            raise DemoError("CIVIC_PG_SCHEMA requires CIVIC_PG_DSN.")
        return None
    params = conninfo_to_dict(dsn)
    host = params.get("host")
    if (
        host not in _LOCAL
        or params.get("hostaddr", _LOCAL[host]) != _LOCAL[host]
        or "service" in params
    ):
        raise DemoError("Set CIVIC_PG_DSN to an explicit loopback database.")
    local = make_conninfo(dsn, hostaddr=_LOCAL[host])
    return PostgresStore(local, schema=os.environ.get("CIVIC_PG_SCHEMA", "civic"))


def _cache(root: Path, store: PostgresStore | None) -> CivicCache | None:
    url = os.environ.get("CIVIC_REDIS_URL")
    if url is None:
        return None
    parts = urlsplit(url)
    if (
        parts.scheme not in ("redis", "rediss")
        or parts.hostname not in _LOCAL
        or parse_qs(parts.query, keep_blank_values=True).keys() - {"db"}
    ):
        raise DemoError("Set CIVIC_REDIS_URL to a loopback Redis database.")
    identity = f"{root.resolve()}:{store.schema if store else 'memory'}"
    return CivicCache(url, namespace="civic:" + sha256(identity.encode()).hexdigest())


def _initialize(
    root: Path, store: PostgresStore | None
) -> tuple[tuple[Parsed, bytes], ...]:
    from .corpus import build_corpus
    from .parsing import parse_document

    if store:
        store.migrate()
        if not store.is_empty():
            return ()
    corpus, cache = root / "corpus", root / "parsed"
    if any(folder.is_symlink() for folder in (root, corpus, cache)):
        raise DemoError("Use a dedicated demo directory without symbolic links.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    items = []
    for doc in build_corpus(corpus):
        data = (corpus / doc.filename).read_bytes()
        items.append((parse_document(doc, data, cache_dir=cache), data))
    if store:
        store.seed(tuple(items), if_empty=True)
        return ()
    return tuple(items)


def _read_json(path: Path, *, expected_hash: str | None = None) -> dict:
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 16 * 1024 * 1024
    ):
        raise DemoError("Expected a regular evaluation file up to 16 MiB.")
    data = path.read_bytes()
    if expected_hash is not None and sha256(data).hexdigest() != expected_hash:
        raise DemoError("Evaluation file checksum mismatch.")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise DemoError("Expected an evaluation object.")
    return record


def _approved(data: dict) -> dict:
    from .api import EvaluationSummary

    summary = EvaluationSummary.model_validate(data, strict=True, extra="forbid")
    size = _SIZE.get(summary.mode.removeprefix("offline-synthetic-"))
    if tuple(row.stage for row in summary.stages) != _STAGES or any(
        row.total != size or row.passed + row.pending + row.errors > row.total
        for row in summary.stages
    ):
        raise DemoError("Expected all five stages and complete result counts.")
    return summary.model_dump()


def _matches_recall(metric: dict) -> bool:
    value = metric["value"]
    for key in ("numerator", "denominator"):
        if key in metric and (type(metric[key]) is not int or metric[key] < 0):
            return False
    found = metric.get("numerator")
    groups = metric.get("denominator")
    if groups is not None and (groups == 0) != (value is None):
        return False
    if found is None:
        return True
    if not groups:
        return (found == 0) == (value in (None, 0))
    return found <= groups and value == found / groups


def _matches_metrics(raw: dict, entries: tuple[_Row, ...]) -> bool:
    attempts = raw.get("attempts", len(entries))
    if not isinstance(attempts, int) or attempts != len(entries):
        return False
    latencies = sorted(row.metrics.latency_ms for row in entries)
    if raw["timing"]["p95_ms"] != latencies[math.ceil(attempts * 0.95) - 1]:
        return False
    final = raw["retrieval"]["final"]
    if not _matches_recall(final["recall@5"]):
        return False
    scores = [row.metrics.mrr5 for row in entries if row.metrics.mrr5 is not None]
    total = sum(scores)
    mrr = final["mrr@5"]
    reported = mrr["value"]
    count = mrr.get("denominator", len(scores))
    numerator = mrr.get("numerator", total)
    if (
        type(count) is not int
        or count != len(scores)
        or type(numerator) not in (int, float)
        or not math.isclose(numerator, total, rel_tol=1e-12)
    ):
        return False
    if not scores:
        return reported is None
    return reported is not None and math.isclose(
        reported, total / len(scores), rel_tol=1e-12
    )


def _publish(directory: Path, root: Path, store: PostgresStore | None) -> None:
    manifest = _Manifest.model_validate(_read_json(directory / "manifest.json"))
    split = manifest.split
    if manifest.smoke or manifest.cases != _SIZE[split]:
        raise DemoError("Only complete dev and test experiments can be published.")
    if split == "test" and not manifest.freeze_sha256:
        raise DemoError("A test evaluation requires a freeze digest.")
    digest = manifest.summary_sha256
    source = _read_json(directory / "summary.json", expected_hash=digest)["stages"]
    rows = _read_json(
        directory / "publication.json", expected_hash=manifest.publication_sha256
    )
    expected = {f"{index:04d}" for index in range(1, _SIZE[split] + 1)}
    if set(rows) != set(_STAGES):
        raise DemoError("Expected exactly S0 through S4 in publication.json.")
    results, stages = {}, []
    for stage in _STAGES:
        raw = source[stage]
        entries = tuple(_Row.model_validate(row) for row in rows[stage])
        counts = Counter(row.status for row in entries)
        if (
            len(entries) != len(expected)
            or {row.case_id for row in entries} != expected
            or any(
                counts[key] != raw[key] for key in ("pass", "fail", "pending", "error")
            )
            or not _matches_metrics(raw, entries)
        ):
            raise DemoError("Evaluation rows disagree with the experiment summary.")
        results[stage] = tuple(row.model_dump() for row in entries)
        final = raw["retrieval"]["final"]
        stages.append(
            {
                "stage": stage,
                "passed": raw["pass"],
                "total": raw["total"],
                "pending": raw["pending"],
                "errors": raw["error"],
                "recall5": final["recall@5"]["value"],
                "mrr5": final["mrr@5"]["value"],
                "p95_ms": raw["timing"]["p95_ms"],
            }
        )
    mode = f"offline-synthetic-{split}"
    approved = _approved({"mode": mode, "stages": stages})
    if root.is_symlink():
        raise DemoError("Use a dedicated demo directory without symbolic links.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if store:
        store.migrate()
        for item in approved["stages"]:
            key = item["stage"]
            store.record_evaluation(
                f"{digest}-{key}", {"mode": mode, **item}, results[key]
            )
    with NamedTemporaryFile(dir=root, delete=False) as output:
        output.write(json.dumps(approved, allow_nan=False).encode())
    Path(output.name).replace(root / _APPROVED)
    print(f"Published {mode}. Restart the API with the same --root.")


def demo_app(root: Path, *, local_ocr: bool = False) -> FastAPI:
    from .api import create_app
    from .corpus import demo_calendar

    tokens = _tokens()
    store = _store()
    cache = _cache(root, store)
    if root.is_symlink():
        raise DemoError("Use a dedicated demo directory without symbolic links.")
    path = root / _APPROVED
    summary = _approved(_read_json(path)) if path.exists() else None
    vision = None
    if local_ocr:
        from .local_ocr import AppleVisionOCR

        try:
            vision = AppleVisionOCR()
        except (ImportError, RuntimeError) as exc:
            raise DemoError(
                "Local OCR unavailable. Check the Apple Vision prerequisites."
            ) from exc

    items = _initialize(root, store)
    return create_app(
        parsed=tuple(row for row, _ in items),
        originals=None
        if store
        else {row.document.document_id: data for row, data in items},
        store=store,
        cache=cache,
        tokens=tokens,
        today=date(2026, 10, 1),
        calendar=demo_calendar(),
        vision_provider=vision,
        summary=summary,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="CivicKB local synthetic demo, fixed at 2026-10-01."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "migrate", help="Apply PostgreSQL migrations using CIVIC_PG_DSN."
    )
    seed = commands.add_parser(
        "seed", help="Prepare local files and seed an empty database."
    )
    serve = commands.add_parser("serve", help="Initialize and run the loopback API.")
    publish = commands.add_parser(
        "publish-evaluation", help="Import a complete offline evaluation."
    )
    for command in (seed, serve, publish):
        command.add_argument(
            "--root",
            type=Path,
            default=Path("runtime/demo"),
            help="Private demo directory (default: runtime/demo).",
        )
    serve.add_argument("--host", choices=_LOCAL, default="127.0.0.1")
    serve.add_argument("--port", type=int, default=28420)
    serve.add_argument(
        "--local-ocr",
        action="store_true",
        help="Enable local Apple Vision for uploads.",
    )
    publish.add_argument(
        "--input", required=True, type=Path, help="Completed experiment directory."
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            if not 1 <= args.port <= 65535:
                parser.error("port must be between 1 and 65535")
            app = demo_app(args.root, local_ocr=args.local_ocr)
            handler = logging.StreamHandler()
            handler.setFormatter(_DemoLog())
            logging.basicConfig(handlers=[handler])
            logging.getLogger("rag_app.core.telemetry").setLevel(logging.INFO)
            uvicorn.run(
                app,
                host=_LOCAL[args.host],
                port=args.port,
                workers=1,
                proxy_headers=False,
                access_log=False,
            )
        elif args.command == "migrate":
            store = _store()
            if not store:
                raise DemoError("migrate requires CIVIC_PG_DSN.")
            store.migrate()
            print("PostgreSQL schema ready.")
        elif args.command == "seed":
            store = _store()
            rows = _initialize(args.root, store)
            print(
                "PostgreSQL catalog ready."
                if store
                else f"Prepared {len(rows)} synthetic documents."
            )
        else:
            _publish(args.input, args.root, _store())
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (
        ValueError,
        KeyError,
        TypeError,
        ArithmeticError,
        OSError,
        RuntimeError,
        PostgresError,
    ) as exc:
        print(
            f"{args.command} failed ({type(exc).__name__}). Check local configuration and inputs.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
