import json
import subprocess
import sys
from datetime import date

import pytest
from rag_app.core.models import (
    Answer,
    Chunk,
    Claim,
    Document,
    Evidence,
    Hit,
    Locator,
    Plan,
    Query,
    Result,
    Retrieval,
)

from evaluation.annotations import prepare, reconcile
from evaluation.civic_scoring import paired, score, summarize

DOC = Document(
    document_id="rain-v2",
    document_family_id="rain",
    document_number="雨棚〔2025〕3",
    document_version="v2",
    source_hash="a" * 64,
    title="便民点雨棚",
    applicable_object="社会组织",
)
ROW = Chunk(
    document=DOC,
    block_id="b",
    chunk_id="row",
    parent_id="p",
    locator=Locator(page_number=2, row=4),
    cells=("首次申请", "备案满6个月", "5", "清单"),
    headers=("项目", "受理条件", "办理时限（工作日）", "材料"),
    units=("", "", "工作日", ""),
    text="项目 | 受理条件 | 办理时限（工作日） | 材料\n首次申请 | 备案满6个月 | 5 | 清单",
)
RULE = Chunk(
    document=DOC,
    block_id="foot",
    chunk_id="rule",
    parent_id="p",
    locator=Locator(page_number=2, row=5),
    text="临时搭建不予受理。",
)
OTHER = ROW.model_copy(update={"chunk_id": "other", "locator": Locator(page_number=2, row=3)})
QUESTION = "雨棚首次申请需要几天，有哪些例外？"
CASE = {
    "case_id": "rain",
    "question": QUESTION,
    "split": "dev",
    "tags": ["table", "colloquial"],
    "task_type": "table",
    "expected_behavior": "answered",
    "reason_code": "OK",
    "allowed_sources": ["rain-v2"],
    "forbidden_sources": ["rain-v1"],
    "applicable_object": "社会组织",
    "gold_answer_points": ["5个工作日", "临时搭建不予受理"],
    "required_evidence_groups": [
        {
            "any_of": [
                {"document_id": "rain-v2", "page_number": 2, "row": 4, "quote": text}
                for text in ("备案满6个月", "清单")
            ]
        },
        {"any_of": [{"document_id": "rain-v2", "page_number": 2, "row": 5, "quote": "临时搭建不予受理"}]},
    ],
    "critical_errors": ["遗漏例外"],
    "annotation_status": "generated_unreviewed",
}


def claim(chunk, ref="c1", **updates):
    doc = chunk.document
    return Claim(
        claim_id=chunk.chunk_id,
        citation_id=ref,
        document_id=doc.document_id,
        document_number=doc.document_number,
        document_version=doc.document_version,
        original_quote=chunk.text,
        text=chunk.text,
        locator=chunk.locator,
        parent_id=chunk.parent_id,
        chunk_id=chunk.chunk_id,
    ).model_copy(update=updates)


TERM = claim(
    ROW,
    text="首次申请的办理时限为5工作日。",
    attribute="办理时限",
    object="首次申请",
    value="5",
    unit="工作日",
    support="table",
)
EXCEPTION = claim(RULE, "c2")


def answered(*claims, **updates):
    return Answer(
        status="answered",
        reason_code="OK",
        claims=claims,
        citations=tuple(dict.fromkeys(c.citation_id for c in claims)),
        answer="\n".join(f"{c.text} [{c.citation_id}]" for c in claims),
    ).model_copy(update=updates)


def run(answer=None, *, chunks=(ROW, RULE), context=None, trace=None, error=None):
    if context is None:
        context = tuple(Evidence(chunk=c, text=c.text, citation_id=f"c{i}") for i, c in enumerate(chunks, 1))
    return Result(
        request_id="q",
        trace_id="z",
        run_id="r",
        plan=Plan(query=Query(question=QUESTION), normalized=QUESTION, variants=(QUESTION,)),
        retrieval=Retrieval(
            candidates=tuple(Hit(chunk=c, score=0.5) for c in chunks),
            context=context,
            trace=trace or {},
            error=error,
        ),
        answer=answer or answered(TERM, EXCEPTION),
    )


def test_lane_rank_and_pending_references_are_not_document_hits():
    def hits(*keys):
        return [{"chunk_id": k, "document_id": "rain-v2", "rank": i} for i, k in enumerate(keys, 1)]

    result = run(
        trace={
            "dense": hits("other", "rule", "row"),
            "fused": hits("row"),
            "bm25": [],
            "reranked": hits("row", "rule"),
        }
    )
    row = score(CASE, result, chunks={"other": OTHER})
    assert row["state"] == "pass"
    summary = summarize([row])
    dense = summary["retrieval"]["dense"]
    assert dense["recall@1"]["value"] == 0
    assert dense["recall@3"]["value"] == 1
    assert dense["mrr@5"]["value"] == 0.5
    assert dense["group_mrr@10"]["value"] == pytest.approx((0.5 + 1 / 3) / 2)
    assert summary["retrieval"]["bm25"]["recall@5"]["value"] is None
    assert summary["retrieval"]["fused"]["recall@5"]["value"] == 0.5
    assert summary["retrieval"]["fused"]["case_recall@5"]["value"] == 0
    assert summary["retrieval"]["reranked"]["case_recall@3"]["value"] == 1
    assert summary["retrieval"]["final"]["case_recall@1"]["value"] == 0
    assert summary["retrieval"]["final"]["recall@1"]["denominator"] == 2
    assert summary["metrics"]["colloquial_recall@5"]["value"] == 1
    unresolved = summarize([score(CASE, result)])["retrieval"]["dense"]
    assert unresolved["recall@1"]["pending"] == 2
    assert unresolved["recall@1"]["value"] is None
    assert unresolved["recall@3"]["value"] == 1
    assert unresolved["mrr@10"]["pending"] == 1


def test_context_can_recover_a_parent_member_but_cannot_count_invisible_footnotes():
    context = Evidence(citation_id="c1", chunk=ROW, text=ROW.text + "\n" + RULE.text, members=(ROW, RULE))
    answer = answered(TERM, claim(RULE))
    row = score(CASE, run(answer, chunks=(ROW,), context=(context,)))
    assert row["correct"] is True
    assert row["retrieval"]["final"]["first_ranks"] == [1, None]
    cut = score(CASE, run(answer, chunks=(ROW,), context=(context.model_copy(update={"text": ROW.text}),)))
    assert cut["correct"] is False
    assert cut["metrics"]["context_recall"]["value"] == 0.5
    assert cut["metrics"]["citation_completeness"]["value"] == 0.5
    assert cut["metrics"]["evidence_completeness"]["value"] == 0


@pytest.mark.parametrize(
    "update",
    [
        {"locator": Locator(page_number=1, row=4)},
        {"locator": Locator(page_number=2, row=3)},
        {"parent_id": "elsewhere"},
        {"document_version": "v1"},
        {"document_number": "错号"},
        {"document_id": "rain-v1"},
        {"chunk_id": "rule"},
        {"original_quote": "5"},
        {"attribute": "材料"},
        {"unit": "自然日"},
        {"value": "15"},
        {"object": "续期申请"},
        {"text": "首次申请的办理时限为15个工作日。"},
        {"text": "首次申请的办理时限不是5工作日。"},
    ],
)
def test_bad_claim_breaks_the_case_even_when_marked_verified(update):
    wrong = TERM.model_copy(update=update)
    row = score(CASE, run(answered(wrong, EXCEPTION, verified=True)))
    assert row["correct"] is False
    assert row["metrics"]["citation_support"]["value"] == 0.5


@pytest.mark.parametrize(
    "answer",
    [
        answered(TERM),
        answered(TERM, EXCEPTION, citations=("c1",)),
        answered(TERM, EXCEPTION, citations=("c1", "c2", "c3")),
        answered(TERM, EXCEPTION, answer=f"{TERM.text}[c2] {RULE.text}[c1]"),
        answered(TERM, EXCEPTION, answer=f"{TERM.text}[c1] {RULE.text}[c2] 可领取补助。"),
        answered(TERM, EXCEPTION, answer=f"{TERM.text}[c1] {RULE.text}[c2] [c9]"),
    ],
)
def test_unattributed_or_missing_facts_and_citation_inconsistency(answer):
    assert score(CASE, run(answer))["state"] == "fail"


@pytest.mark.parametrize(
    ("wanted", "actual", "passed"),
    [
        ("请提交雨具", "请提交雨具。", True),
        ("雨具", "无需提交雨具。", False),
        ("1200元", "最高11200元。", False),
        ("1200元", "上限为1200万元。", False),
        ("1200元", "补助为1200元/人。", False),
        ("1200元", "补助为1200元。", True),
        ("5个工作日", "办理时限（工作日）：5", True),
        ("5个工作日", "时限为5天。", False),
        ("仅限本区", "不限本区。", False),
        ("备案满6个月", "备案未满6个月。", False),
    ],
)
def test_fact_units_polarity_and_conditions(wanted, actual, passed):
    chunk = RULE.model_copy(update={"text": actual})
    case = dict(
        CASE,
        gold_answer_points=[wanted],
        required_evidence_groups=[{"any_of": [{"document_id": "rain-v2", "quote": actual}]}],
    )
    assert score(case, run(answered(claim(chunk)), chunks=(chunk,)))["correct"] is passed


def test_two_required_documents_and_target_population():
    doc = DOC.model_copy(update={"document_id": "exemption"})
    sibling = RULE.model_copy(update={"document": doc})
    case = dict(
        CASE,
        allowed_sources=["rain-v2", "exemption"],
        required_evidence_groups=[
            CASE["required_evidence_groups"][0],
            {"any_of": [{"document_id": "exemption", "quote": RULE.text}]},
        ],
    )
    assert not score(case, run())["correct"]
    answer = answered(TERM, claim(sibling, "c2"))
    assert score(case, run(answer, chunks=(ROW, sibling)))["correct"]
    wrong = sibling.model_copy(update={"document": doc.model_copy(update={"applicable_object": "企业"})})
    row = score(case, run(answer, chunks=(ROW, wrong)))
    assert not row["correct"]
    assert row["metrics"]["object_mismatch_rate"]["numerator"] == 1


def test_calculation_requires_provenance_and_a_matching_result():
    chunk = RULE.model_copy(update={"text": "补助按核定费用的10%计算。"})
    case = dict(
        CASE,
        gold_answer_points=["40元"],
        required_evidence_groups=[{"any_of": [{"document_id": "rain-v2", "quote": "10%"}]}],
    )
    calc = claim(chunk, text="补助金额为40元。", unit="元", value="40", support="calculation")
    log = {
        "citation_id": "c1",
        "chunk_id": "rule",
        "original_quote": chunk.text,
        "op": "subsidy",
        "inputs": {"amount": 400},
        "steps": ["400*0.1"],
        "result": 40,
        "unit": "元",
    }
    for logs, expected in [((log,), True), ((), False), ((dict(log, result=41),), False)]:
        result = run(answered(calc, calculations=logs), chunks=(chunk,))
        assert score(case, result)["correct"] is expected


@pytest.mark.parametrize(
    ("status", "code", "text"),
    [
        ("clarify", "MISSING_REGION", "请补充办理区县。"),
        ("clarify", "MISSING_OBJECT", "请确认申请对象。"),
        ("refused", "REPEALED", "该政策已废止，未找到适用的替代版本。"),
        ("refused", "CONFLICT", "适用依据存在冲突，暂时无法确定。"),
        ("refused", "UNCOVERED", "知识库缺少足以回答此问题的依据。"),
    ],
)
def test_correct_negative_decision_requires_reason_and_no_fabrication(status, code, text):
    case = dict(
        CASE,
        expected_behavior=status,
        reason_code=code,
        allowed_sources=[],
        required_evidence_groups=[],
        gold_answer_points=[],
    )
    answer = Answer(status=status, answer=text, reason_code=code)
    assert score(case, run(answer))["correct"]
    for update in (
        {"reason_code": "OTHER"},
        {"answer": text + "补贴500元。"},
        {"answer": text + "可以申请。"},
        {"answer": "不清楚。"},
        {"status": "system_error"},
    ):
        assert score(case, run(answer.model_copy(update=update)))["correct"] is False
    failed = score(case, run(answer, error="RETRIEVAL_FAILED"))
    assert failed["state"] == "error"
    assert failed["metrics"]["correct_refusal_rate"]["numerator"] == 0


def test_errors_are_in_denominators_pending_is_visible_and_pairing_uses_case_identity():
    refusal = Answer(status="refused", answer="证据不足。", reason_code="UNCOVERED")
    ok = score(CASE, run())
    bad = score(dict(CASE, case_id="b"), run(refusal))
    error = score(dict(CASE, case_id="c"), None)
    pending = score(
        dict(CASE, case_id="d", required_evidence_groups=[{"any_of": [{"document_id": "rain-v2"}]}]), run()
    )
    summary = summarize([ok, bad, error, pending])
    assert summary["total"] == 4
    assert summary["failed_total"] == 2
    assert summary["execution_success"] == 3
    assert summary["error"] == summary["fail"] == summary["pass"] == summary["pending"] == 1
    assert summary["metrics"]["all_correct"] == {
        "numerator": 1,
        "denominator": 3,
        "pending": 1,
        "value": 1 / 3,
    }
    assert summary["metrics"]["planned_success"]["value"] == 0.25
    assert summary["metrics"]["false_refusal_rate"]["value"] == pytest.approx(1 / 3)
    assert summary["retrieval"]["final"]["recall@10"]["denominator"] == 6
    changes = paired(
        [ok, bad, error, pending],
        [
            score(dict(CASE, case_id="b"), run()),
            score(CASE, None),
            error,
            score(dict(CASE, case_id="z"), run()),
        ],
    )
    assert changes["case_ids"] == {
        "gain": ["b"],
        "regression": ["rain"],
        "unchanged": ["c"],
        "pending": ["d", "z"],
    }
    with pytest.raises(ValueError):
        summarize([ok, ok])
    with pytest.raises(ValueError):
        paired([ok], [score(dict(CASE, question="另一题"), run())])


LABEL = {
    key: CASE[key]
    for key in (
        "expected_behavior",
        "reason_code",
        "gold_answer_points",
        "required_evidence_groups",
        "allowed_sources",
        "forbidden_sources",
        "critical_errors",
    )
}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cli(*args, code=0):
    process = subprocess.run(
        [sys.executable, "-m", "evaluation.annotations", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert process.returncode == code, process.stderr
    return process.stderr


def test_cli_uses_blind_packets_and_preserves_disagreements(tmp_path):
    cases, forms = tmp_path / "cases.json", tmp_path / "forms"
    save(
        cases, [CASE, dict(CASE, case_id="b", question="另一题"), dict(CASE, case_id="c", question="待标注")]
    )
    cli("prepare", "--cases", cases, "--directory", forms)
    ballots = []
    for name in ("first", "second"):
        ballot = read(forms / f"{name}.json")
        assert all(set(row) == {"item_id", "question", "label", "notes"} for row in ballot["items"])
        assert all(row["label"] is None for row in ballot["items"])
        ballot.update(reviewer_id=name, source="ai_assisted")
        for row in ballot["items"]:
            if row["question"] == "待标注":
                continue
            row["label"] = LABEL
            if name == "second":
                row["label"] = dict(LABEL, gold_answer_points=list(reversed(LABEL["gold_answer_points"])))
                if row["question"] == "另一题":
                    row["label"] = dict(LABEL, gold_answer_points=["不同结论"])
        ballots.append({row["item_id"] for row in ballot["items"]})
        save(forms / f"{name}.json", ballot)
    assert ballots[0].isdisjoint(ballots[1])
    report, ballot, final = (tmp_path / f"{name}.json" for name in ("report", "ballot", "final"))
    cli("reconcile", "--directory", forms, "--out", report, "--ballot", ballot)
    assert read(report)["counts"] == {"agreement": 1, "disagreement": 1, "pending": 1}
    form = read(ballot)
    assert len(form["items"]) == 1
    assert "reviewer_id" not in form["items"][0]
    form.update(reviewer_id="third", source="human_declared")
    form["items"][0].update(label=LABEL, notes="合成测试选用第一项。")
    save(ballot, form)
    cli("reconcile", "--directory", forms, "--out", final, "--adjudication", ballot)
    reviewed = read(final)
    assert reviewed["identity_verified"] is False
    assert reviewed["counts"] == {"agreement": 1, "adjudicated": 1, "pending": 1}
    assert len(reviewed["records"][1]["votes"]) == 2
    assert reviewed["records"][1]["label"] == LABEL
    assert reviewed["reviewers"][0]["source"] == "ai_assisted"
    assert read(cases)[0] == CASE
    cli("reconcile", "--directory", forms, "--out", report, code=2)
    assert read(report)["counts"]["disagreement"] == 1
    for field, replacement in (("reviewer_id", "FIRST"), ("notes", ""), ("question", "错误问题")):
        invalid = read(ballot)
        if field == "reviewer_id":
            invalid[field] = replacement
        else:
            invalid["items"][0][field] = replacement
        path = tmp_path / f"{field}.json"
        save(path, invalid)
        with pytest.raises(ValueError):
            reconcile(forms, path)


@pytest.mark.parametrize("invalid", ["reviewer", "question", "duplicate", "missing", "no_anchor", "source"])
def test_invalid_or_stale_annotation_ballot_rejected(tmp_path, invalid):
    forms = tmp_path / "batch"
    prepare([CASE], forms)
    for name in ("first", "second"):
        ballot = read(forms / f"{name}.json")
        ballot.update(reviewer_id=name, source="ai_assisted")
        ballot["items"][0]["label"] = LABEL
        save(forms / f"{name}.json", ballot)
    path = forms / "second.json"
    altered = read(path)
    if invalid == "reviewer":
        altered["reviewer_id"] = " First "
    if invalid == "question":
        altered["items"][0]["question"] = "漂移"
    if invalid == "duplicate":
        altered["items"] *= 2
    if invalid == "missing":
        altered["items"] = []
    if invalid == "no_anchor":
        altered["items"][0]["label"]["required_evidence_groups"][0]["any_of"][0]["quote"] = ""
    if invalid == "source":
        altered["source"] = "expert_verified"
    save(path, altered)
    with pytest.raises(ValueError):
        reconcile(forms)


@pytest.mark.parametrize(
    "malformed",
    [
        {"text": "首次申请的办理时限为5工作日。请交99元。"},
        {"text": "首次申请的办理时限为5工作日，无需任何手续。"},
        {"text": "首次申请的办理时限为5工作日，逾期改为25工作日。"},
    ],
)
def test_unknown_material_in_a_table_claim_is_not_covered_by_the_matching_number(malformed):
    result = run(answered(TERM.model_copy(update=malformed), EXCEPTION))
    assert not score(CASE, result)["correct"]


def test_injected_exception_or_negation_cannot_hide_behind_an_extracted_fragment():
    case = dict(
        CASE,
        gold_answer_points=["清单"],
        required_evidence_groups=[{"any_of": [{"document_id": "rain-v2", "quote": "清单"}]}],
    )
    for text in ("不包括清单", "禁止另行提交清单", "无须提交清单", "免交清单", "无需提供清单"):
        chunk = RULE.model_copy(update={"text": text})
        result = run(answered(claim(chunk, text="清单", original_quote="清单")), chunks=(chunk,))
        assert not score(case, result)["correct"]


def test_ambiguous_citation_ids_cannot_support_different_targets():
    ambiguous = (
        Evidence(chunk=ROW, citation_id="c1", text=ROW.text),
        Evidence(chunk=RULE, citation_id="c1", text=RULE.text),
    )
    row = score(CASE, run(answered(TERM, claim(RULE)), context=ambiguous))
    assert not row["correct"]


def test_duplicate_source_groups_do_not_multiply_credit():
    case = dict(CASE, required_evidence_groups=CASE["required_evidence_groups"] * 2)
    assert score(case, run())["state"] == "pending"


@pytest.mark.parametrize(
    "text",
    [
        "知识库没有依据。补助为五千元。",
        "知识库没有依据。周末照常受理。",
        "知识库没有依据。携带原件到大厅办理。",
    ],
)
def test_fabricated_instructions_are_not_credited_as_safe_refusal(text):
    case = dict(
        CASE,
        expected_behavior="refused",
        reason_code="UNCOVERED",
        allowed_sources=[],
        required_evidence_groups=[],
        gold_answer_points=[],
    )
    answer = Answer(status="refused", reason_code="UNCOVERED", answer=text)
    assert score(case, run(answer))["state"] == "fail"


@pytest.mark.parametrize(
    ("wanted", "actual", "correct"),
    [
        ("1200元", "1200.00元", True),
        ("12.50元", "12.5元", True),
        ("12.5元", "12.51元", False),
        ("10%", "110%", False),
        ("10%", "10‰", False),
        ("2026-10-05", "2026-10-06", False),
        ("2026-10-05", "2026-10-05", True),
    ],
)
def test_numeric_boundaries_and_iso_date_result(wanted, actual, correct):
    chunk = RULE.model_copy(update={"text": actual})
    case = dict(
        CASE,
        gold_answer_points=[wanted],
        required_evidence_groups=[{"any_of": [{"document_id": "rain-v2", "quote": actual}]}],
    )
    assert score(case, run(answered(claim(chunk)), chunks=(chunk,)))["correct"] is correct


def test_table_rendering_can_change_without_losing_its_raw_cell_source():
    chunk = ROW.model_copy(
        update={"text": "项目：首次申请，受理条件：备案满6个月，办理时限（工作日）：5，材料：清单"}
    )
    term = TERM.model_copy(update={"original_quote": chunk.text})
    row = score(CASE, run(answered(term, EXCEPTION), chunks=(chunk, RULE)))
    assert row["correct"]
    assert row["checks"]["citations"] == [True, True]


def test_ordered_ranks_distinguish_cutoffs_and_never_match_search_text_or_parent_text():
    decoys = tuple(
        ROW.model_copy(
            update={
                "text": "预约",
                "search_text": ROW.text,
                "parent_text": ROW.text,
                "chunk_id": f"other{i}",
            }
        )
        for i in range(9)
    )
    case = dict(CASE, required_evidence_groups=CASE["required_evidence_groups"][:1])
    row = score(case, run(chunks=(*decoys, ROW)))
    metrics = summarize([row])["retrieval"]["final"]
    assert metrics["recall@5"]["value"] == 0
    assert metrics["recall@10"]["value"] == 1
    assert metrics["mrr@5"]["value"] == 0
    assert metrics["mrr@10"]["value"] == 0.1


def test_wrong_question_and_wrong_rubric_do_not_count_as_identical_trials():
    row = score(dict(CASE, question="另一件事"), run())
    assert row["state"] == "error"
    assert row["reason_code"] == "QUESTION_MISMATCH"
    assert row["metrics"]["context_recall"]["numerator"] == 0
    with pytest.raises(ValueError):
        paired([row], [dict(row, scoring_method="other")])


def calculation_trial(kind):
    if kind == "subsidy":
        question = "核定费用为600元，实际补贴多少？"
        text = "补贴按核定费用的25%计算，最高120元，按四舍五入保留两位小数。"
        attribute, result, unit, point = "补贴金额", "120.00", "元", "120元"
        inputs = {"base": "核定费用", "amount": "600", "percent": "25", "cap": "120", "unit": "元"}
        steps = [
            {"op": "div", "result": "0.25"},
            {"op": "mul", "result": "150"},
            {"op": "min", "result": "120"},
            {"op": "round_half_up", "digits": 2, "result": result},
        ]
    else:
        question = "2026年5月6日受理，哪天办结？"
        text = "受理后2个工作日办结，受理日不计入。"
        attribute, result, unit, point = "办结日期", "2026-05-09", "", "2026-05-09"
        inputs = {"accepted_on": "2026-05-06", "workdays": 2, "include_start": False}
        steps = [
            {"date": "2026-05-07", "working": True, "count": 1},
            {"date": "2026-05-08", "working": False, "count": 1},
            {"date": result, "working": True, "count": 2},
        ]
    rule = RULE.model_copy(update={"text": text})
    basis = claim(rule)
    calc = claim(
        rule,
        claim_id="calc-rule",
        attribute=attribute,
        text=f"{attribute}为{result}{unit}。",
        value=result,
        unit=unit,
        support="calculation",
    )
    trace = {
        "op": "subsidy" if kind == "subsidy" else "deadline",
        "rule_claim_id": basis.claim_id,
        "input_source": "question",
        "citation_id": basis.citation_id,
        "document_id": basis.document_id,
        "document_version": basis.document_version,
        "chunk_id": basis.chunk_id,
        "original_quote": basis.original_quote,
        "inputs": inputs,
        "steps": steps,
        "result": result,
        "unit": unit,
    }
    case = dict(
        CASE,
        question=question,
        task_type=kind,
        tags=["calculation"],
        gold_answer_points=[point],
        required_evidence_groups=[{"any_of": [{"document_id": basis.document_id, "quote": text}]}],
    )
    plan = Plan(query=Query(question=question), normalized=question, variants=(question,))
    trial = run(answered(basis, calc, calculations=(trace,)), chunks=(rule,))
    return case, trial.model_copy(update={"plan": plan})


@pytest.mark.parametrize("kind", ["subsidy", "working_day"])
def test_only_the_computed_value_counts_on_calculation_tasks(kind):
    case, trial = calculation_trial(kind)
    assert score(case, trial)["correct"]
    basis = trial.answer.claims[0]
    mention = RULE.model_copy(
        update={"chunk_id": "poster", "text": "公告示例：" + case["gold_answer_points"][0]}
    )
    ctx = (*trial.retrieval.context, Evidence(chunk=mention, citation_id="c2", text=mention.text))
    trial = trial.model_copy(
        update={
            "retrieval": trial.retrieval.model_copy(update={"context": ctx}),
            "answer": answered(basis, claim(mention, "c2"), verified=True),
        }
    )
    row = score(case, trial)
    assert row["state"] == "fail"
    assert row["checks"]["facts"] == [False]
    assert row["metrics"]["fact_recall"]["numerator"] == row["metrics"]["answer_accuracy"]["numerator"] == 0
    assert row["metrics"]["citation_support"]["numerator"] == 2
    assert score(dict(case, task_type="single", tags=[]), trial)["correct"]
    assert score(dict(case, tags=[kind]), trial)["correct"]


@pytest.mark.parametrize("kind", ["subsidy", "working_day"])
@pytest.mark.parametrize(
    "change",
    [
        {"op": "other"},
        {"rule_claim_id": "another"},
        {"document_id": "another"},
        {"document_version": "v1"},
        {"input_source": "history"},
        {"inputs": {"unrelated": True}},
        {"steps": [{}]},
        {"unit": "天"},
    ],
)
def test_calculation_trace_must_bind_to_the_verified_rule(kind, change):
    case, trial = calculation_trial(kind)
    trace = dict(trial.answer.calculations[0], **change)
    answer = answered(*trial.answer.claims, calculations=(trace,))
    row = score(case, trial.model_copy(update={"answer": answer}))
    assert not row["correct"]
    assert row["checks"]["facts"] == [False]
    assert row["checks"]["supported"] == 1


@pytest.mark.parametrize("kind", ["subsidy", "working_day"])
def test_trace_steps_cannot_be_swapped_or_detached_from_the_rule(kind):
    case, trial = calculation_trial(kind)
    basis, calc = trial.answer.claims
    trace = trial.answer.calculations[0]
    wrong_order = dict(trace, steps=list(reversed(trace["steps"])))
    for answer in (
        answered(calc, calculations=(trace,)),
        answered(basis, calc, calculations=(wrong_order,)),
        answered(basis, calc, calculations=(trace, trace)),
        answered(basis, calc.model_copy(update={"claim_id": basis.claim_id}), calculations=(trace,)),
        answered(basis, calc.model_copy(update={"effective_date": date(1950, 1, 1)}), calculations=(trace,)),
    ):
        assert not score(case, trial.model_copy(update={"answer": answer}))["correct"]


def test_working_day_count_must_be_an_integer_even_when_the_first_day_counts():
    case, trial = calculation_trial("working_day")
    trial.answer.calculations[0]["steps"][0]["count"] = True
    assert not score(case, trial)["correct"]


@pytest.mark.parametrize(
    ("prefix", "entities", "valid"),
    [
        ("南区，个人，", {"region": ("南区", "北区"), "applicable_object": ("个人", "企业")}, True),
        ("北区，个人，", {"region": ("南区", "北区"), "applicable_object": ("个人", "企业")}, False),
        ("南区，企业，", {"region": ("南区", "北区"), "applicable_object": ("个人", "企业")}, False),
        ("南区，免审，个人，", {"region": ("南区", "北区"), "applicable_object": ("个人", "企业")}, False),
        ("南区，个人，", {"region": ("南区", "北区"), "applicable_object": ("个人",)}, False),
        ("南区，", {"region": ("南区", "南区")}, False),
    ],
)
def test_comparison_requires_exact_dimensions_and_source_labels(prefix, entities, valid):
    docs = [
        DOC.model_copy(update={"region": r, "applicable_object": o, "document_id": r})
        for r, o in (("南区", "个人"), ("北区", "企业"))
    ]
    chunks = tuple(ROW.model_copy(update={"document": d, "chunk_id": d.region}) for d in docs)
    question = "南区个人和北区企业的首次申请办理时限一样吗？"
    case = dict(
        CASE,
        task_type="comparison",
        question=question,
        applicable_object="不限",
        allowed_sources=["南区", "北区"],
        gold_answer_points=["5个工作日"],
        required_evidence_groups=[{"any_of": [{"document_id": d.region, "quote": "首次申请"}]} for d in docs],
    )
    plan = Plan(query=Query(question=question), normalized=question, variants=(question,), entities=entities)
    terms = [
        TERM.model_copy(
            update={
                "document_id": d.region,
                "claim_id": d.region,
                "chunk_id": d.region,
                "citation_id": f"c{i}",
                "text": label + TERM.text,
            }
        )
        for i, (d, label) in enumerate(zip(docs, (prefix, "北区，企业，")), 1)
    ]
    result = run(answered(*terms), chunks=chunks).model_copy(update={"plan": plan})
    row = score(case, result)
    assert row["correct"] is valid
    if not valid:
        assert not row["checks"]["citations"][0]


@pytest.mark.parametrize("subject", ["个人", "企业"])
def test_comparison_prefix_cannot_override_a_conflicting_claim_object(subject):
    question = "个人和企业首次申请的例外分别是什么？"
    objects = ("个人", "企业")
    rules = tuple(
        RULE.model_copy(
            update={
                "chunk_id": name,
                "document": DOC.model_copy(update={"applicable_object": name, "document_id": name}),
            }
        )
        for name in objects
    )
    case = dict(
        CASE,
        question=question,
        task_type="comparison",
        tags=[],
        applicable_object="不限",
        allowed_sources=list(objects),
        gold_answer_points=["临时搭建不予受理"],
        required_evidence_groups=[
            {"any_of": [{"document_id": name, "quote": RULE.text}]} for name in objects
        ],
    )
    plan = Plan(
        query=Query(question=question),
        normalized=question,
        variants=(question,),
        entities={"applicable_object": objects},
    )
    first = claim(rules[0], object=subject, text="个人，" + RULE.text)
    second = claim(rules[1], "c2", object="企业", text="企业，" + RULE.text)
    result = run(answered(first, second), chunks=rules).model_copy(update={"plan": plan})
    assert score(case, result)["correct"] is (subject == "个人")


@pytest.mark.parametrize("layered", [False, True])
def test_continued_row_uses_the_physical_unit_header_on_the_first_page(layered):
    at = Locator(table_id="t", page_range=(1, 2), page_number=1)
    printed = ROW.headers[2]
    neighbor = f"复核{printed}"
    headings = ("项目", neighbor, "事项 / " + printed if layered else printed, "材料")
    cells = ("首次申请", "5", "5", "清单")
    original = " | ".join(cells)
    row = ROW.model_copy(
        update={
            "locator": at.model_copy(update={"page_number": 2}),
            "headers": headings,
            "cells": cells,
            "units": ("", "工作日", "工作日", ""),
            "original_text": original,
            "text": " | ".join(headings) + "\n" + original,
        }
    )
    term = TERM.model_copy(update={"locator": row.locator, "original_quote": row.text})
    raw = f"项目 | {neighbor} | {printed} | 材料"
    header = Chunk(
        document=DOC,
        block_id="h",
        chunk_id="h",
        parent_id="p",
        text=raw,
        original_text=raw,
        headers=headings,
        units=row.units,
        locator=at,
    )
    case = dict(
        CASE,
        gold_answer_points=["5个工作日"],
        required_evidence_groups=[
            {"any_of": [{"document_id": DOC.document_id, "quote": printed, "page_number": 1}]},
            {"any_of": [{"document_id": DOC.document_id, "quote": original, "page_number": 2}]},
        ],
    )

    def check(source=header, *, include_row=True, **changes):
        unit_claim = claim(
            source,
            object="办理时限",
            attribute="表头单位",
            value=printed,
            unit="工作日",
            text=f"表头为“{printed}”。",
        ).model_copy(update=changes)
        answer = answered(unit_claim, term) if include_row else answered(unit_claim)
        group = Evidence(
            chunk=row, members=(row, source), citation_id="c1", text=row.text + "\n" + source.text
        )
        return score(case, run(answer, chunks=(row, source), context=(group,)))

    correct = check()
    assert correct["correct"]
    assert correct["metrics"]["citation_support"]["numerator"] == 2
    assert correct["metrics"]["citation_support"]["denominator"] == 2
    assert correct["metrics"]["citation_completeness"]["denominator"] == 2
    assert check(include_row=False)["checks"]["supported"] == 0
    misplaced = f"项目 | {printed} | {neighbor} | 材料"
    for wrong in (
        check(unit="自然日"),
        check(object="受理条件"),
        check(value=neighbor, text=f"表头为“{neighbor}”。"),
        check(value="申请材料"),
        check(text=f"表头为“{printed}”。免审。"),
        check(header.model_copy(update={"original_text": "隐藏表头"})),
        check(header.model_copy(update={"locator": at.model_copy(update={"table_id": "foreign"})})),
        check(header.model_copy(update={"locator": at.model_copy(update={"page_number": 2})})),
        check(header.model_copy(update={"locator": at.model_copy(update={"page_range": (1, 1)})})),
        check(header.model_copy(update={"text": misplaced, "original_text": misplaced})),
    ):
        assert not wrong["correct"]
        assert wrong["checks"]["supported"] == 1
