from datetime import date

import pytest
from rag_app.core.calculations import CalculationError, compute
from rag_app.core.models import Claim, Plan, Query

SUBSIDY = "补贴按核定费用的25%计算，最高980元，按四舍五入保留两位小数。"
DEADLINE = "受理后2个工作日办结，受理日不计入。"


def source(quote):
    return Claim(
        claim_id="f1", citation_id="c1", document_id="doc", document_number="试字4号",
        document_version="2", chunk_id="chunk", original_quote=quote, text=quote,
    )


def calculation(question, kind="subsidy"):
    return Plan(query=Query(question=question), normalized=question, variants=(question,),
                intents=("calculation", kind))


@pytest.mark.parametrize(("cost", "result"), [("12.02", "3.01"), ("5000", "980.00"), ("0", "0.00")])
def test_exact_decimal_cap_and_trace(cost, result):
    plan = calculation(f"核定费用为{cost}元，补贴金额是多少？")
    claim, record = compute(plan, (source(SUBSIDY),), None)
    assert claim.text == f"补贴金额为{result}元。"
    assert (record["result"], record["unit"]) == (result, "元")
    assert record["inputs"] == {"base": "核定费用", "amount": cost, "unit": "元", "percent": "25", "cap": "980"}
    assert record["input_source"] == "question"
    assert (record["original_quote"], record["citation_id"], record["chunk_id"]) == (SUBSIDY, "c1", "chunk")
    assert [step["op"] for step in record["steps"]] == ["div", "mul", "min", "round_half_up"]


@pytest.mark.parametrize("item", [
    "核定费用为12.002元", "核定费用为10美元", "核定费用为20万元", "核定费用为-10元",
    "核定费用约50元", "核定费用为10元或40元", "报价为12元", "核定费用是3*5元",
])
def test_no_implicit_base_units_or_expressions(item):
    with pytest.raises(CalculationError, match="MISSING_PARAMETER"):
        compute(calculation(f"{item}，算一下补贴"), (source(SUBSIDY),), None)


@pytest.mark.parametrize("rule", [
    SUBSIDY.replace("，最高980元", ""), SUBSIDY.replace("25%", "125%"),
    SUBSIDY.replace("按四舍五入保留两位小数", "另行通知"), SUBSIDY.replace("25%", "25元"),
    SUBSIDY.replace("980元", "980美元"), "仅部分家庭" + SUBSIDY,
])
def test_missing_or_inapplicable_rule(rule):
    with pytest.raises(CalculationError, match="UNCOVERED"):
        compute(calculation("核定费用为110元能领多少补贴"), (source(rule),), None)


def test_conflicting_rates_are_not_resolved_by_rank():
    rules = source(SUBSIDY), source(SUBSIDY.replace("25%", "26%"))
    with pytest.raises(CalculationError, match="CONFLICT"):
        compute(calculation("核定费用为110元能领多少补贴"), rules, None)


@pytest.mark.parametrize("date_text", ["2026年1月1日受理", "受理日为2026-01-01", "受理日期是2026/1/1"])
def test_deadline_uses_explicit_closures_and_makeup_day(date_text):
    plan = calculation(f"{date_text}，哪天办结？", "deadline")
    calendar = {date(2026, 1, 2): False, date(2026, 1, 3): True, date(2026, 1, 4): True}
    claim, record = compute(plan, (source(DEADLINE),), calendar)
    assert claim.text == "办结日期为2026-01-04。"
    assert record["inputs"]["accepted_on"] == "2026-01-01"
    assert [step["count"] for step in record["steps"]] == [0, 1, 2]
    assert compute(plan, (source(DEADLINE),), calendar.__getitem__) == (claim, record)


@pytest.mark.parametrize("calendar", [None, {}, {date(2026, 1, 2): True}, lambda day: "工作日", lambda day: 1])
def test_missing_or_ambiguous_calendar(calendar):
    plan = calculation("2026年1月1日受理，何时办结？", "deadline")
    with pytest.raises(CalculationError, match="CALENDAR_UNAVAILABLE"):
        compute(plan, (source(DEADLINE),), calendar)


@pytest.mark.parametrize("date_text", ["2026年2月30日受理", "2026-02-01申请", "2026-01-01受理或2026-01-02受理"])
def test_no_assumed_or_impossible_start(date_text):
    plan = calculation(f"{date_text}，何时办结？", "deadline")
    with pytest.raises(CalculationError, match="MISSING_PARAMETER"):
        compute(plan, (source(DEADLINE),), lambda day: True)


@pytest.mark.parametrize("service", ["储能补助", "充电设施补贴"])
def test_deadline_for_subsidized_service_keeps_date_and_calendar_checks(service):
    question = f"{service}于2026年1月1日受理，哪天办结？"
    plan = calculation(question, "deadline").model_copy(update={
        "query": Query(question=question, service_item=service),
    })
    rules = source(DEADLINE), source(SUBSIDY)
    result, trace = compute(plan, rules, lambda _: True)
    assert result.value == "2026-01-03" and trace["op"] == "deadline"
    with pytest.raises(CalculationError, match="CALENDAR_UNAVAILABLE"):
        compute(plan, rules, None)


@pytest.mark.parametrize("intents", [("calculation", "deadline"), ("calculation", "deadline", "subsidy")])
def test_deadline_and_separate_subsidy_amount_cannot_share_one_result(intents):
    question = "储能补贴于2026年1月1日受理，核定费用82元，补贴金额和办结日期分别是多少？"
    plan = calculation(question).model_copy(update={
        "query": Query(question=question, service_item="储能补贴"), "intents": intents,
    })
    with pytest.raises(CalculationError, match="UNCOVERED"):
        compute(plan, (source(DEADLINE), source(SUBSIDY)), lambda _: True)
