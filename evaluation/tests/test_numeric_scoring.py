import pytest

from evaluation.civic_scoring import score, summarize
from evaluation.tests.test_civic_scoring import CASE, RULE, answered, claim, run


@pytest.mark.parametrize(
    ("wanted", "actual", "correct"),
    [
        ("500元", "1,500元", False),
        ("500元", "１，５００元", False),
        ("500元", "１,５００元", False),
        ("500元", "1，500元", False),
        ("500元", "1,000,500元", False),
        ("500元", "100-1,500元", False),
        ("500元", "2026-10-05，500元", True),
        ("1", "1,500元", False),
        ("1500元", "１，５００元", True),
        ("１，５００元", "1500元", True),
        ("1,500.25元", "１５００．２５元", True),
        ("1500.25元", "1,500.251元", False),
        ("1500元", "－１，５００元", False),
        ("1500元", "−1500元", False),
        ("-1500元", "－１，５００元", True),
        ("1500元", "1,500万元", False),
        ("1500元", "1500元／人", False),
        ("1500元", "1500元每户", False),
    ],
)
def test_numeric_facts_and_evidence_use_whole_quantities(wanted, actual, correct):
    chunk = RULE.model_copy(update={"text": f"补贴金额为{actual}。"})
    case = dict(
        CASE,
        gold_answer_points=[wanted],
        required_evidence_groups=[{"any_of": [{"document_id": chunk.document.document_id, "quote": wanted}]}],
    )
    row = score(case, run(answered(claim(chunk)), chunks=(chunk,)))
    summary = summarize([row])
    assert row["correct"] is correct
    assert summary["metrics"]["all_correct"]["denominator"] == 1
    assert summary["metrics"]["planned_success"]["denominator"] == 1
    for metric in ("fact_recall", "context_recall", "citation_completeness"):
        assert summary["metrics"][metric]["value"] == int(correct)
    assert summary["retrieval"]["final"]["recall@1"]["value"] == int(correct)


@pytest.mark.parametrize(("wanted", "correct"), [("1500元", True), ("500元", False), ("1500.01元", False)])
def test_grouping_preserves_decimal_equivalence_only_for_the_amount(wanted, correct):
    chunk = RULE.model_copy(update={"text": "补贴金额为１，５００．００元。"})
    case = dict(
        CASE,
        gold_answer_points=[wanted],
        required_evidence_groups=[
            {"any_of": [{"document_id": chunk.document.document_id, "quote": "补贴金额"}]}
        ],
    )
    row = score(case, run(answered(claim(chunk)), chunks=(chunk,)))
    assert row["checks"]["facts"] == [correct]
    assert row["checks"]["context"] == [True]
