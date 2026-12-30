import gzip
import json

import pytest

from evaluation.civic_eval import run_stage
from evaluation.civic_stages import stages


@pytest.mark.parametrize(
    "malformed",
    [{"question": "问" * 2001}, {"question": None}, {"question": 42}, {}],
    ids=["overlong", "null", "number", "missing"],
)
def test_invalid_query_counts_as_error_and_stage_continues(
    tmp_path, malformed, capsys, caplog
):
    label = {
        "expected_behavior": "refused",
        "reason_code": "UNCOVERED",
        "allowed_sources": [],
        "forbidden_sources": [],
        "gold_answer_points": [],
        "required_evidence_groups": [],
    }
    cases = [
        {**label, "case_id": "before", "question": "如何申请更新图书柜？"},
        {**label, "case_id": "invalid", **malformed},
        {**label, "case_id": "after", "question": "更新图书柜需要哪些材料？"},
    ]
    path = tmp_path / "stage.jsonl.gz"
    summary, outcomes = run_stage(path, stages(0)["S0"], (), cases)
    with gzip.open(path, "rt") as stream:
        rows = [json.loads(line) for line in stream]
    assert [row["state"] for row in rows] == ["pass", "error", "pass"]
    assert [item["correct"] for item in outcomes] == [True, False, True]
    assert summary["attempts"] == summary["total"] == 3
    assert summary["returned"] == summary["metrics"]["all_correct"]["numerator"] == 2
    assert summary["metrics"]["all_correct"]["denominator"] == 3
    assert summary["exceptions"] == {"ValidationError": 1}
    assert rows[1]["exception"] == "ValidationError"
    assert rows[1]["prediction"] is None
    assert rows[1]["elapsed_ms"] >= 0
    captured = capsys.readouterr()
    output = (
        json.dumps([summary, rows, outcomes])
        + captured.err
        + captured.out
        + caplog.text
    )
    for detail in ("Traceback", "validation error", "errors.pydantic.dev"):
        assert detail not in output
