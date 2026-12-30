import pytest
from rag_app.core.models import Answer, Evidence, Locator

from evaluation.civic_scoring import score
from evaluation.tests.test_civic_scoring import (
    CASE,
    EXCEPTION,
    ROW,
    RULE,
    TERM,
    answered,
    claim,
    run,
)


@pytest.mark.parametrize(
    ("first", "second", "supported"),
    [
        ("[c1]", "[c2]", 2),
        ("[c1][c2]", "[c2]", 1),
        ("[c2][c1]", "[c1][c2]", 0),
        ("[c2]", "[c1]", 0),
        ("[c1][c1]", "[c2]", 1),
    ],
)
def test_each_fact_must_cite_only_its_bound_sources(first, second, supported):
    rendered = f"{EXCEPTION.text}{second}{TERM.text}{first}"
    row = score(CASE, run(answered(TERM, EXCEPTION, answer=rendered)))
    assert row["checks"]["attributed"] is (supported == 2)
    assert row["metrics"]["citation_support"]["numerator"] == supported
    assert row["metrics"]["citation_support"]["denominator"] == 2
    assert row["correct"] is (supported == 2)


@pytest.mark.parametrize("rendered", [f"{RULE.text}[c2][c1]", f"{RULE.text}[c1]{RULE.text}[c2]"])
def test_one_fact_can_be_supported_by_two_sources(rendered):
    second = RULE.model_copy(update={"chunk_id": "other-rule"})
    case = dict(
        CASE,
        gold_answer_points=[RULE.text],
        required_evidence_groups=CASE["required_evidence_groups"][1:],
    )
    answer = answered(claim(RULE), claim(second, "c2", claim_id=RULE.chunk_id), answer=rendered)
    row = score(case, run(answer, chunks=(RULE, second)))
    assert row["correct"]
    assert row["checks"]["supported"] == row["checks"]["bindings"] == 2


@pytest.mark.parametrize(
    ("status", "reason", "text", "correct"),
    [
        ("clarify", "AMBIGUOUS_SOURCE", "请确认要查询的文件和具体位置。", True),
        ("clarify", "AMBIGUOUS_SCOPE", "请确认办理地区、事项和适用对象。", True),
        ("clarify", "AMBIGUOUS_SCOPE", "请确认办理日期、地区、事项和适用对象。", True),
        ("clarify", "AMBIGUOUS_SCOPE", "请确认办理日期、地区、事项和适用对象。明天自动生效。", False),
        ("clarify", "MISSING_REGION", "请补充办理区县。", True),
        (
            "clarify",
            "MISSING_REGION",
            "请补充办理区县。请提供申请材料和缴费凭证。",
            False,
        ),
        ("clarify", "MISSING_REGION", "请补充办理区县和缴费凭证。", False),
        ("clarify", "MISSING_REGION", "请补充办理区县。该地区无需申请。", False),
        ("refused", "UNCOVERED", "没有联系电话。", False),
        ("refused", "UNCOVERED", "没有补贴。", False),
        ("refused", "UNCOVERED", "没有申请资格。", False),
        ("refused", "UNCOVERED", "知识库没有依据。没有补贴。", False),
        ("refused", "UNCOVERED", "资料不足。可直接申请。", False),
        ("refused", "UNCOVERED", "知识库缺少足以回答此问题的依据。", True),
        ("refused", "UNCOVERED", "资料不足，无法确定。", True),
    ],
)
def test_negative_response_cannot_add_a_factual_answer(status, reason, text, correct):
    case = dict(
        CASE,
        expected_behavior=status,
        reason_code=reason,
        allowed_sources=[],
        gold_answer_points=[],
        required_evidence_groups=[],
    )
    row = score(case, run(Answer(status=status, reason_code=reason, answer=text)))
    metric = "clarification_accuracy" if status == "clarify" else "correct_refusal_rate"
    assert row["correct"] is correct
    assert row["metrics"][metric]["value"] == int(correct)
    assert row["metrics"][metric]["denominator"] == 1


@pytest.mark.parametrize("forged", [False, True])
def test_inherited_table_note_requires_its_own_physical_source(forged):
    table = Locator(page_number=1, page_range=(1, 2), table_id="t", row=4)
    row = ROW.model_copy(
        update={
            "locator": table,
            "text": ROW.text + "\n" + RULE.text,
            "original_text": ROW.text.splitlines()[1],
            "footnotes": (RULE.text,),
        }
    )
    note = RULE.model_copy(
        update={
            "locator": Locator(page_number=2, page_range=(1, 2), table_id="t"),
            "original_text": RULE.text,
        }
    )
    group = Evidence(citation_id="c1", chunk=row, text=row.text, members=(row, note))
    term = TERM.model_copy(update={"locator": table})
    exception = claim(
        row if forged else note,
        original_quote=note.text,
        text=note.text,
        attribute="例外",
    )
    ref = {"document_id": row.document.document_id, "page_number": 1, "quote": "备案满6个月"}
    case = dict(CASE, gold_answer_points=["5工作日"], required_evidence_groups=[{"any_of": [ref]}])
    result = run(answered(term, exception, verified=True), chunks=(row, note), context=(group,))
    scored = score(case, result)
    assert scored["correct"] is not forged
    assert scored["metrics"]["citation_support"]["denominator"] == 2
    assert scored["metrics"]["citation_support"]["numerator"] == (1 if forged else 2)

    note_ref = {"document_id": row.document.document_id, "quote": note.text}
    note_case = dict(case, gold_answer_points=[note.text], required_evidence_groups=[{"any_of": [note_ref]}])
    evidence = score(note_case, result)
    assert evidence["retrieval"]["final"]["first_ranks"] == [2]
    assert evidence["checks"]["context"] == [True]
    assert evidence["checks"]["citations"] == [not forged]
