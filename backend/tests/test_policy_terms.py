from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

TODAY = date(2026, 7, 1)
ITEM = "共享书屋改造"
FEE_REQUEST = ITEM + "费用是多少？"
LIMIT_REQUEST = ITEM + "的办理时限是多少？"
DEADLINE = "受理后3个工作日办结，受理日不计入。"
DUE_REQUEST = ITEM + "，2026年7月1日受理，何时办结？"
PAYMENT = "补贴按核定费用的30%计算，最高850元，按四舍五入保留两位小数。"
PAY_REQUEST = ITEM + "，核定费用为240元，能领多少补贴？"


def ask(text, question, **filters):
    raw = text.encode()
    doc = Document(
        document_id="reading", document_family_id="library", document_version="2",
        document_number="阅字19号", title=ITEM + "实施办法", filename="library.md",
        service_item=ITEM, source_hash=sha256(raw).hexdigest(), effective_from=date(2024, 1, 1),
    )
    bench = Workbench((parse_document(doc, raw),), today=TODAY, calendar=lambda day: True)
    return bench.ask(Query(question=question, **filters)).answer


def denied(answer):
    assert answer.status in {"refused", "clarify"}
    assert not (answer.verified or answer.claims or answer.citations or answer.calculations)


@pytest.mark.parametrize("text", [
    "费用为18元。费用为36元。",
    "费用为18元。\n\n收费标准为36元。",
    "自2026年5月1日起，费用为18元。费用为36元。",
    "费用为18元，费用为36元。",
    "费用统一为18元。费用统一为36元。",
])
def test_incompatible_fees_in_one_notice_are_a_conflict(text):
    answer = ask(text, FEE_REQUEST)
    denied(answer)
    assert answer.reason_code == "CONFLICT"


def test_fee_scope_and_precision_are_preserved():
    answer = ask("首次申请费用为18元。首次申请收费标准为18.00元。续期费用为36元。", FEE_REQUEST)
    assert answer.verified
    assert {(c.object, c.value) for c in answer.claims} == {
        ("首次申请", "18"), ("首次申请", "18.00"), ("续期", "36"),
    }


def test_fee_comparison_preserves_the_applicant_and_unit_scale():
    answer = ask("个人费用为1800元。企业费用为2000元。个人收费标准为0.18万元。", FEE_REQUEST)
    assert answer.verified and {c.value for c in answer.claims} == {"1800", "2000", "0.18"}


def test_specific_applicant_cannot_borrow_the_other_fee():
    answer = ask("个人费用为18元。企业费用为36元。", "个人申请" + FEE_REQUEST)
    assert answer.verified and [c.value for c in answer.claims] == ["18"]
    denied(ask("企业费用为36元。", "个人申请" + FEE_REQUEST))


def test_second_requested_field_cannot_hide_a_fee_conflict():
    text = "办理时限为4个工作日，费用为18元。办理时限为4个工作日，费用为36元。"
    answer = ask(text, ITEM + "的办理时限和费用是多少？")
    denied(answer)
    assert answer.reason_code == "CONFLICT"


@pytest.mark.parametrize("term", [
    "现场复核期间中止计时。", "公示未结束的，办结日期顺延。", "补正所需时间不计入。",
    "2026年7月2日至2026年7月4日暂停计时。", "补交材料期间停止计算工作日。",
    "现场审核阶段计时中止。", "补正材料的时间不计算在内。", "公示未结束的，期限延长5日。",
])
def test_unresolved_workday_adjustment_is_not_lost_in_a_separate_paragraph(term):
    denied(ask(DEADLINE + "\n\n" + term, DUE_REQUEST))


@pytest.mark.parametrize("term", [
    "核定费用须达到241元。", "每户最低发放100元。", "实际比例为40%。", "按核定费用的35%计算。",
    "结算时向下取整。", "计算结果只保留一位小数。", "申请人须为企业。", "仅适用于社会组织。",
    "申请人限企业。",
])
def test_a_condition_without_a_repeated_topic_still_constrains_the_amount(term):
    denied(ask(PAYMENT + "\n\n" + term, PAY_REQUEST))


def test_applicant_and_amount_conditions_are_cited_at_the_boundary():
    terms = ("申请人须为企业。", "核定费用须达到240元。", PAYMENT)
    text = "".join(terms)
    denied(ask(text, "个人办理" + PAY_REQUEST))
    answer = ask(text, "企业办理" + PAY_REQUEST)
    assert answer.verified and answer.calculations[0]["result"] == "72.00"
    assert {c.original_quote for c in answer.claims} == set(terms)


def test_publication_and_statistics_do_not_restrict_calculations():
    metadata = (
        "发布日期：2025年11月1日。适用对象：不限。上年度办结率为98%。2025年按核定费用的45%计算。"
        "历史统计：累计核定费用900万元。上年度累计暂停计时4天。旧版规则：按核定费用的55%计算。"
        "例如：按核定费用的40%计算。"
    )
    amount = ask(metadata + PAYMENT, PAY_REQUEST)
    assert amount.verified and amount.calculations[0]["result"] == "72.00"
    due = ask(metadata + DEADLINE, DUE_REQUEST)
    assert due.verified and due.calculations[0]["result"] == "2026-07-04"


def test_metadata_repeating_the_applicant_is_not_a_second_payment_rule():
    header = "办理事项：共享书屋改造；适用对象：个人；文号：阅字19号。"
    answer = ask(header + PAYMENT, "个人办理" + PAY_REQUEST)
    assert answer.verified and answer.calculations[0]["result"] == "72.00"
    denied(ask(header + PAYMENT, "企业办理" + PAY_REQUEST))
    denied(ask(header.replace("文号：阅字19号", "核定费用须达到300元") + PAYMENT, "个人办理" + PAY_REQUEST))


@pytest.mark.parametrize("period", [
    "自2025年1月1日至2026年6月30日", "自2026年7月2日起", "截至2026年6月30日",
    "2026-07-02至2026-12-31", "自2026年2月30日至2026年7月1日",
    "有效期至2026年6月30日", "自2026年7月2日施行",
    "自2025年1月1日起至2025年12月31日止", "自2025年1月1日至12月31日", "2025-01-01 - 2025-12-31",
])
def test_a_valid_document_cannot_activate_an_inapplicable_clause(period):
    denied(ask(f"{period}，办理时限为9个工作日。", LIMIT_REQUEST))


def test_a_comparison_binds_each_term_to_its_own_inclusive_day():
    old = "自2025年1月1日至2026年6月30日，办理时限为9个工作日。"
    new = "自2026年7月1日至2026年12月31日，办理时限为4个工作日。"
    current = ask(old + new, LIMIT_REQUEST)
    assert current.verified and [c.original_quote for c in current.claims] == [new]
    prior = date(2026, 6, 30)
    both = ask(old + new, "比较2026年6月30日和2026年7月1日" + ITEM + "的办理时限。")
    assert both.verified
    assert {(c.effective_date, c.original_quote) for c in both.claims} == {(prior, old), (TODAY, new)}


def test_multiple_periods_in_a_quote_cannot_validate_a_future_term():
    text = "自2026年7月1日起，办理时限为9个工作日；自2027年7月1日起，办理时限为4个工作日。"
    answer = ask(text, LIMIT_REQUEST)
    assert "4个工作日" not in answer.answer
    assert answer.status == "refused" or (answer.verified and "9个工作日" in answer.answer)


def test_overlapping_terms_on_the_same_day_require_consistent_durations():
    first = "自2026年1月1日至2026年12月31日，办理时限为9个工作日。"
    second = "自2026年7月1日起，办理时限为4个工作日。"
    answer = ask(first + second, LIMIT_REQUEST)
    denied(answer)
    assert answer.reason_code == "CONFLICT"


def test_duration_comparison_distinguishes_other_actions_and_extensions():
    text = "办理时限为5个工作日，材料须在1个工作日内补齐。补正时，办理时限顺延2个工作日。"
    answer = ask(text, LIMIT_REQUEST)
    assert answer.verified and "5个工作日" in answer.answer and "顺延2个工作日" in answer.answer


@pytest.mark.parametrize(("text", "question"), [(PAYMENT, PAY_REQUEST), ("办理时限为4个工作日。", LIMIT_REQUEST)])
def test_separate_commencement_clause_binds_the_following_rule(text, question):
    applies = "本办法自2026年7月2日起执行。"
    denied(ask(applies + text, question))
    answer = ask(applies + text, question, as_of=date(2026, 7, 2))
    assert answer.verified and {c.original_quote for c in answer.claims} == {applies, text}
