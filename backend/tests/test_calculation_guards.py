from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.calculations import CalculationError, compute
from rag_app.core.models import Claim, Document, Plan, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

TODAY = date(2026, 7, 18)
PAYMENT = "补贴按核定费用的20%计算，最高620元，按四舍五入保留两位小数。"
REQUEST = "庭院复绿，核定费用为250元，补贴金额是多少？"
DEADLINE = "受理后3个工作日办结，受理日不计入。"
DATE_REQUEST = "庭院复绿，2026年7月1日受理，何时办结？"


def ask(text, question=REQUEST, **filters):
    raw = text.encode()
    document = Document(
        document_id="notice", document_family_id="garden", document_number="庭字08号",
        document_version="1", source_hash=sha256(raw).hexdigest(), title="庭院复绿指南",
        service_item="庭院复绿", filename="garden.md", effective_from=date(2025, 1, 1),
    )
    bench = Workbench((parse_document(document, raw),), today=TODAY, calendar=lambda day: True)
    return bench.ask(Query(question=question, **filters)).answer


def denied(answer):
    assert answer.status in {"refused", "clarify"}
    assert not (answer.verified or answer.calculations or answer.claims or answer.citations)


@pytest.mark.parametrize("condition", [
    "核定费用低于250.01元不予补贴。", "核定费用不超过250元不予补贴。",
    "核定费用超过249.99元不予补贴。", "核定成本低于250元不予补贴。",
    "每笔补贴最低为70元。", "补贴在审核通过后另行核定。", "本补贴仅限连续经营满一年者。",
    "本补贴仅适用于2025年1月1日至2026年7月17日。", "以下补贴自2026年7月19日起执行。",
    "本补贴仅适用于2026年2月30日至2026年12月1日。",
])
def test_restrictive_or_unresolved_rule_never_releases_payment(condition):
    denied(ask(PAYMENT + condition))


def test_incomplete_conflicting_rate_cannot_be_ignored():
    answer = ask(PAYMENT + "补贴按核定费用的45%计算。")
    denied(answer)
    assert answer.reason_code == "CONFLICT"


@pytest.mark.parametrize("condition", [
    "核定费用低于250元不予补贴。", "核定费用超过250元不予补贴。",
    "本补贴仅适用于2026年7月18日至2026年7月18日。", "以下补贴自2026年7月18日起执行。",
])
def test_inclusive_boundary_keeps_rule_and_condition(condition):
    answer = ask(condition + PAYMENT)
    assert answer.verified and answer.calculations[0]["result"] == "50.00"
    assert {c.original_quote for c in answer.claims} == {condition, PAYMENT}


def test_period_checked_on_the_requested_day():
    policy = "本补贴仅适用于2025年7月1日至2025年7月31日。" + PAYMENT
    denied(ask(policy))
    answer = ask(policy, as_of=date(2025, 7, 31))
    assert answer.verified and answer.calculations[0]["result"] == "50.00"


def test_all_constraints_must_hold_even_when_the_cap_would_bind():
    policy = "本补贴仅限企业。核定费用低于4000元不予补贴。注：临时摊点不予受理。" + PAYMENT
    boundary = REQUEST.replace("250元", "4,000元")
    denied(ask(policy, "个人申请" + boundary))
    denied(ask(policy, "企业申请" + boundary.replace("4,000", "3999.99")))
    denied(ask(policy, "企业临时摊点申请" + boundary))
    answer = ask(policy, "企业申请" + boundary)
    assert answer.verified and answer.calculations[0]["result"] == "620.00"


@pytest.mark.parametrize("condition", ["本补贴仅限企业。", "个人不予补贴。"])
def test_subject_required_and_checked_against_inclusions_and_exclusions(condition):
    policy = condition + PAYMENT
    answer = ask(policy)
    denied(answer)
    assert answer.reason_code == "MISSING_OBJECT"
    denied(ask(policy, "个人办理" + REQUEST))
    denied(ask(policy, "非企业申请" + REQUEST))
    for answer in (ask(policy, "公司申办" + REQUEST), ask(policy, applicable_object="企业")):
        assert answer.verified and answer.calculations[0]["result"] == "50.00"


@pytest.mark.parametrize("basis", [
    "非核定费用为250元", "未核定费用为250元", "并不是核定费用为250元",
    "核定费用为250元以上", "核定费用为250元以内", "核定费用为250元至300元",
    "核定费用为250元/户", "核定费用为250元及以上", "核定费用为250元（含）以下", "核定费用为250元多",
])
def test_calculation_requires_a_single_exact_affirmed_basis(basis):
    answer = ask(PAYMENT, REQUEST.replace("核定费用为250元", basis))
    denied(answer)
    assert answer.reason_code == "MISSING_PARAMETER"


@pytest.mark.parametrize("exception", ["审核期间暂停计时。", "7月2日至7月4日暂停计时。", "补正时间不计入办理时限。"])
def test_compute_rejects_unresolved_deadline_adjustment(exception):
    plan = Plan(query=Query(question=DATE_REQUEST), normalized=DATE_REQUEST, variants=(DATE_REQUEST,),
                intents=("calculation", "deadline"))
    claims = tuple(Claim(
        claim_id=f"fact{i}", citation_id="c1", document_id="notice", document_number="庭字08号",
        document_version="1", chunk_id="chunk", original_quote=text, text=text,
    ) for i, text in enumerate((DEADLINE, exception)))
    with pytest.raises(CalculationError, match="UNCOVERED"):
        compute(plan, claims, lambda day: True)


@pytest.mark.parametrize("suspension", ["审核期间暂停计时。", "7月2日至7月4日暂停计时。"])
def test_calendar_alone_cannot_resolve_a_suspension(suspension):
    answer = ask(DEADLINE, DATE_REQUEST)
    assert answer.verified and answer.calculations[0]["result"] == "2026-07-04"
    denied(ask(DEADLINE + suspension, DATE_REQUEST))
