import json
from hashlib import sha256

import pytest
from rag_app.core.server import main


def _write(path, value):
    data = json.dumps(value).encode()
    path.write_bytes(data)
    return sha256(data).hexdigest()


def _retrieval(mrr):
    return {"final": {"recall@5": {"value": 0.75}, "mrr@5": {"value": mrr}}}


@pytest.mark.parametrize(
    "change",
    [
        {"attempts": 2},
        {"attempts": None},
        {"attempts": 80.0},
        {"timing": {"p95_ms": 75}},
        {"retrieval": _retrieval(0)},
        {"retrieval": _retrieval(None)},
    ],
    ids=["attempts", "null-attempts", "float-attempts", "p95", "mrr", "null-mrr"],
)
def test_inconsistent_summary_cannot_replace_approved_results(
    tmp_path, monkeypatch, change
):
    monkeypatch.delenv("CIVIC_PG_DSN", raising=False)
    monkeypatch.delenv("CIVIC_PG_SCHEMA", raising=False)
    stages = {
        f"S{i}": {
            "total": 80,
            "attempts": 80,
            "pass": 77,
            "error": 1,
            "pending": 1,
            "fail": 1,
            "timing": {"p95_ms": 76},
            "retrieval": _retrieval(0.5),
        }
        for i in range(5)
    }
    rows = []
    for i, status in enumerate(["error", "pending", "fail"] + ["pass"] * 77, 1):
        recall, mrr = {1: (0, 0), 3: (1, 1), 4: (1, 0.5)}.get(i, (None, None))
        rows.append(
            {
                "case_id": f"{i:04d}",
                "status": status,
                "metrics": {"latency_ms": 81 - i, "recall5": recall, "mrr5": mrr},
            }
        )
    manifest = {
        "split": "dev",
        "cases": 80,
        "smoke": False,
        "publication_sha256": _write(
            tmp_path / "publication.json", dict.fromkeys(stages, rows)
        ),
    }

    def publish():
        manifest["summary_sha256"] = _write(
            tmp_path / "summary.json", {"stages": stages}
        )
        _write(tmp_path / "manifest.json", manifest)
        return main(
            [
                "publish-evaluation",
                "--input",
                str(tmp_path),
                "--root",
                str(tmp_path / "out"),
            ]
        )

    assert publish() == 0
    approved = tmp_path / "out/approved-evaluation.json"
    before = approved.read_bytes()
    assert json.loads(before)["stages"][-1]["recall5"] == 0.75
    stages["S4"].update(change)
    assert publish() == 1
    assert approved.read_bytes() == before
