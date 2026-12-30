import json
from hashlib import sha256

import pytest
from rag_app.core.server import main


def _write(path, payload):
    data = json.dumps(payload).encode()
    path.write_bytes(data)
    return sha256(data).hexdigest()


@pytest.fixture
def publish(tmp_path, monkeypatch):
    monkeypatch.delenv("CIVIC_PG_DSN", raising=False)
    monkeypatch.delenv("CIVIC_PG_SCHEMA", raising=False)
    root = tmp_path / "out"
    args = ["publish-evaluation", "--input", str(tmp_path), "--root", str(root)]

    def run(recall, mrr, scores=((1, 1), (0, 0))):
        stage = {
            "total": 80,
            "pass": 79,
            "error": 1,
            "fail": 0,
            "pending": 0,
            "timing": {"p95_ms": 76},
            "retrieval": {"final": {"recall@5": recall, "mrr@5": mrr}},
        }
        stages = dict.fromkeys((f"S{i}" for i in range(5)), stage)
        rows = []
        for i in range(1, 81):
            hit, rr = scores[i - 1] if i <= len(scores) else (None, None)
            rows.append(
                {
                    "case_id": f"{i:04d}",
                    "status": "error" if i == 2 else "pass",
                    "metrics": {"recall5": hit, "mrr5": rr, "latency_ms": i},
                }
            )
        manifest = {
            "split": "dev",
            "cases": 80,
            "smoke": False,
            "summary_sha256": _write(tmp_path / "summary.json", {"stages": stages}),
            "publication_sha256": _write(
                tmp_path / "publication.json", dict.fromkeys(stages, rows)
            ),
        }
        _write(tmp_path / "manifest.json", manifest)
        return main(args)

    return run, root / "approved-evaluation.json"


@pytest.mark.parametrize(
    "omit", [(), ("numerator",), ("denominator",), ("numerator", "denominator")]
)
def test_group_weighted_recall_and_non_null_mrr(publish, omit):
    run, approved = publish
    recall = {"value": 0.6, "numerator": 3, "denominator": 5}
    mrr = {"value": 0.5, "numerator": 1.0, "denominator": 2}
    for field in omit:
        del recall[field], mrr[field]
    assert run(recall, mrr) == 0
    result = json.loads(approved.read_bytes())["stages"][-1]
    assert result["recall5"] == 0.6
    assert result["mrr5"] == 0.5


def test_mrr_accepts_roundoff_from_accumulated_reciprocal_ranks(publish):
    run, approved = publish
    total = 0.0
    for _ in range(80):
        total += 1 / 3
    recall = {"value": 1, "numerator": 80, "denominator": 80}
    mrr = {"value": total / 80, "numerator": total, "denominator": 80}
    assert run(recall, mrr, scores=[(1, 1 / 3)] * 80) == 0
    assert json.loads(approved.read_bytes())["stages"][0]["mrr5"] == total / 80


@pytest.mark.parametrize(
    ("recall", "mrr"),
    [
        ({"value": 1}, {}),
        ({"value": None}, {}),
        ({"numerator": 3.0}, {}),
        ({"numerator": -3, "denominator": -5}, {}),
        ({"numerator": None}, {}),
        ({"denominator": False}, {}),
        ({"denominator": 0, "numerator": 0}, {}),
        ({"denominator": "5"}, {}),
        ({}, {"numerator": 2, "denominator": 4}),
        ({}, {"numerator": 0.5}),
        ({}, {"numerator": True}),
        ({}, {"numerator": -1}),
        ({}, {"numerator": float("nan")}),
        ({}, {"numerator": None}),
        ({}, {"denominator": 2.0}),
        ({}, {"denominator": None}),
        ({}, {"denominator": 80}),
    ],
)
def test_bad_counters_preserve_approved_file(publish, recall, mrr):
    run, approved = publish
    empty = {"value": None, "numerator": 0, "denominator": 0}
    assert run(empty, empty, scores=()) == 0
    before = approved.read_bytes()
    assert (
        run(
            {"value": 0.6, "numerator": 3, "denominator": 5} | recall,
            {"value": 0.5, "numerator": 1.0, "denominator": 2} | mrr,
        )
        == 1
    )
    assert approved.read_bytes() == before
