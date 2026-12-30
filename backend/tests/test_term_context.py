from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

ITEM = "庭院照明改造"
SUBSIDY = "补贴按核定费用的20%计算，最高760元，按四舍五入保留两位小数。"
PAY = ITEM + "，核定费用350元，补贴金额是多少？"
DEADLINE = "受理后2个工作日办结，受理日不计入。"
DUE = ITEM + "，2026年4月8日受理，何时办结？"
TITLE = "清河市照明管理办法  清建〔2024〕36号  "
RULES = [(SUBSIDY, PAY, "70.00"), (DEADLINE, DUE, "2026-04-10")]


def ask(text, question, domain="civic"):
    raw = text.encode()
    doc = Document(
        document_id="guide", document_family_id="guide", document_version="1",
        document_number="清建〔2024〕36号", filename="guide.md", domain=domain,
        title="清河市照明管理办法" if domain == "civic" else "操作规程",
        service_item=ITEM if domain == "civic" else "",
        effective_from=date(2024, 1, 1), source_hash=sha256(raw).hexdigest(),
    )
    calendar = {date(2026, 4, 9): True, date(2026, 4, 10): True}
    bench = Workbench((parse_document(doc, raw),), today=date(2026, 4, 12), calendar=calendar)
    result = bench.ask(Query(question=question, domain=domain))
    assert result.retrieval.context
    return result.answer


def denied(answer):
    assert answer.status in {"refused", "clarify"}
    assert not (answer.verified or answer.claims or answer.citations or answer.calculations)


@pytest.mark.parametrize("term", ["申请人必须是企业。", "申请主体须为企业。", "申请人应当为公司。"])
def test_required_applicant_is_checked_and_cited(term):
    text = term + SUBSIDY
    denied(ask(text, "个人办理" + PAY))
    missing = ask(text, PAY)
    denied(missing)
    assert missing.reason_code == "MISSING_OBJECT"
    answer = ask(text, "企业办理" + PAY)
    assert answer.verified and answer.calculations[0]["result"] == "70.00"
    assert {c.original_quote for c in answer.claims} == {term, SUBSIDY}


@pytest.mark.parametrize("restriction", [
    "申请人必须年满50岁。", "申请主体须符合本地户籍要求。", "申报主体须是企业。",
    f"办理事项：{ITEM}  申请人须为企业  适用对象：个人。",
    f"办理事项：{ITEM}  仅限本地  适用对象：个人。",
])
def test_unconfirmed_qualifications_cannot_be_treated_as_metadata(restriction):
    denied(ask(restriction + SUBSIDY, "个人办理" + PAY))


@pytest.mark.parametrize(("rule", "question", "value"), RULES)
@pytest.mark.parametrize("header", [
    TITLE + "适用对象：家庭  2024-09-01起施行。", TITLE + "适用对象：家庭户2024年9月1日起执行\n",
    "适用对象： 家庭户    自2025年1月2日起生效。", TITLE + "适用对象：家庭  2024-09-01起施行  ",
    TITLE + "适用对象为家庭。", "适用对象：家庭2026年4月8日起施行。",
    "适用对象：家庭户  2026.4.8施行。", "适用对象：家庭自2026年4月8日起至2026年4月20日止。",
    f"办理事项：{ITEM}  适用对象：家庭  2024-09-01起施行。",
])
def test_matching_metadata_does_not_hide_the_rule(header, rule, question, value):
    answer = ask(header + rule, "家庭办理" + question)
    assert answer.verified and answer.calculations[0]["result"] == value
    assert rule in answer.calculations[0]["original_quote"]
    assert any("适用对象" in c.original_quote for c in answer.claims)


@pytest.mark.parametrize(("rule", "question", "_value"), RULES)
@pytest.mark.parametrize(("term", "applicant"), [
    ("企业  2024-09-01起施行", "家庭"), ("家庭  2024-09-01起施行", ""),
    ("个人且年满50岁", "个人"), ("个人  且年满50岁  2024-09-01起施行", "个人"),
    ("家庭，且须持有登记证", "家庭"), ("家庭；条件：连续居住满一年", "家庭"),
    ("家庭2027-01-01起施行", "家庭"), ("家庭自2024年1月1日至2025年1月1日", "家庭"),
    ("家庭  2026年2月30日起执行", "家庭"), ("家庭  2024-09-01起施行且仅限本地", "家庭"),
    ("家庭  2024-09-01起施行", "非家庭"),
])
def test_metadata_requires_the_whole_applicant_and_valid_period(term, applicant, rule, question, _value):
    denied(ask(f"{TITLE}适用对象：{term}。{rule}", applicant + "办理" + question))


def test_deadline_header_is_checked_at_acceptance():
    denied(ask(TITLE + "适用对象：家庭  2026-04-09起施行。" + DEADLINE, "家庭办理" + DUE))


@pytest.mark.parametrize("exception", [
    "4月9日不计入工作日。", "2026-04-09不计入办理时限。", "4月9日不计算在内。",
])
def test_calendar_cannot_override_an_excluded_day(exception):
    denied(ask(DEADLINE + "\n\n" + exception, DUE))


@pytest.mark.parametrize("condition", ["{}异常时", "当{}发生故障时，", "{}出现异常后", "{}异常时，记录不全时，"])
def test_warning_conditions_cannot_switch_equipment(condition):
    question = "压装机异常时材料不全，可以继续运行吗？应先如何处理？"
    action = "压装机异常应立即停止远程测试并联系值班员。"
    warning = condition + "严禁为了补齐记录继续运行。"
    denied(ask(action + warning.format("输送带"), question, "equipment"))
    answer = ask(action + warning.format("压装机"), question, "equipment")
    assert answer.verified and answer.answer.startswith(action) and warning.format("压装机") in answer.answer


@pytest.mark.parametrize("condition", ["材料不齐，", "该设备异常时，"])
def test_generic_warning_still_supports_an_explicit_stop(condition):
    question = "压装机异常时材料不全，可以继续运行吗？应先如何处理？"
    action = "压装机异常应立即停止远程测试并联系值班员。"
    warning = condition + "严禁为了补齐记录继续运行。"
    answer = ask(action + warning, question, "equipment")
    assert answer.verified and answer.answer.startswith(action) and warning in answer.answer


def test_policy_title_and_notice_number_preserve_applicant_constraint():
    header = "澄江区老旧小区公共照明设施更新奖励政策  澄建〔2025〕68号  适用对象：个人  2025-03-01起施行。"
    text = header + SUBSIDY
    denied(ask(text, "家庭办理" + PAY))
    answer = ask(text, "自然人办理" + PAY)
    assert answer.verified and answer.calculations[0]["result"] == "70.00"
    assert {c.original_quote for c in answer.claims} == {header, SUBSIDY}
