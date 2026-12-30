from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

RULE = "补助按核定费用的18%计算，最高850元，按四舍五入保留两位小数。"
TERM = "受理后2个工作日内办结，受理当日不计入。"
ACCOUNT = "补助发放至申请人本人的社保卡。"
RECIPIENT = "收款人为申请人本人。"
CHANNEL = "发放方式为银行转账。"
TIMING = "补助于审批通过后五日内到账。"
ISSUE = "补助于审批通过后三日内发放。"
CALENDAR = {date(2026, 5, 7): True, date(2026, 5, 8): False, date(2026, 5, 9): True}


def ask(question, policy=RULE + TERM, *, service="古树养护", calendar=None):
    raw = policy.encode()
    doc = Document(
        document_id="tree", document_number="树养甲号", document_family_id="tree-policy",
        title="古树养护办事指南", service_item=service, source_hash=sha256(raw).hexdigest(),
        effective_from=date(2026, 1, 1), document_version="a", filename="tree.md",
    )
    workbench = Workbench((parse_document(doc, raw),), today=date(2026, 6, 8), calendar=calendar)
    return workbench.ask(Query(question=f"{service}，{question}？"))


def stopped(result, reason="UNCOVERED"):
    answer = result.answer
    status = "clarify" if reason in {"MISSING_PARAMETER", "MISSING_OBJECT"} else "refused"
    assert (answer.status, answer.reason_code) == (status, reason)
    assert not (answer.verified or answer.claims or answer.citations or answer.calculations)


@pytest.mark.parametrize(("question", "evidence"), [
    ("补助会打到哪张卡", ACCOUNT),
    ("补助打款到谁的账号", ACCOUNT),
    ("补助能打给谁", RECIPIENT),
    ("补助通过什么渠道发放", CHANNEL),
    ("补助走哪个渠道", CHANNEL),
    ("补助是现金还是转账", CHANNEL),
    ("补助何时到账", TIMING),
    ("补助一般隔多少天到账", TIMING),
    ("补助多长时间到账", TIMING),
    ("补助多久能发放", ISSUE),
    ("补助什么时候能发下来", ISSUE),
    ("核定费用为300元，补助什么时候到账", TIMING),
])
def test_payment_details_require_the_matching_field(question, evidence):
    stopped(ask(question))
    result = ask(question, RULE + TERM + ACCOUNT + RECIPIENT + CHANNEL + TIMING + ISSUE)
    assert result.answer.verified and not result.answer.calculations
    assert [claim.original_quote for claim in result.answer.claims] == [evidence]
    assert result.answer.claims[0].attribute in result.plan.required


@pytest.mark.parametrize(("question", "fact"), [
    ("补助打到哪个账户", ACCOUNT),
    ("补助发给谁", RECIPIENT),
    ("补助如何拨付", CHANNEL),
    ("补助何时到账", TIMING),
    ("补助何时发放", ISSUE),
    ("补助分几次发放", "补助分两次发放。"),
])
def test_payment_dates_apply_to_specific_details_inside_a_current_policy(question, fact):
    current = "本补助自2026年1月1日至2026年6月8日。"
    assert ask(question, current + RULE + fact).answer.verified
    for inactive in ("本补助自2026年1月1日至2026年6月7日。", "补贴有效期自2026年6月9日起。"):
        stopped(ask(question, inactive + RULE + fact))
        assert ask("受理后几个工作日办结", inactive + RULE + TERM).answer.verified


@pytest.mark.parametrize(("field", "left", "right"), [
    ("发放方式", CHANNEL, "发放方式为现金。"),
    ("到账时间", "到账时间为办结后3个工作日。", "到账时间为办结后7个工作日。"),
    ("收款人", RECIPIENT, "收款人为申请单位。"),
    ("发放账户", ACCOUNT, "收款账户为申请人的银行账户。"),
    ("发放时间", ISSUE, "补助于审批通过后七日内发放。"),
    ("发放频次", "补贴分三次发放。", "补贴按季发放。"),
])
def test_same_period_incompatible_payment_instructions_cannot_both_be_verified(field, left, right):
    question = "补助的" + field + "是什么"
    assert ask(question, left + left).answer.verified
    stopped(ask(question, left + right), "CONFLICT")


@pytest.mark.parametrize("restriction", ["申请人须为企业。", "本补助仅限企业。", "个人不予补贴。"])
def test_payment_channel_preserves_applicant_restrictions(restriction):
    question = "申请时，补助的发放方式是什么"
    result = ask("企业" + question, restriction + CHANNEL)
    assert result.answer.verified
    assert {c.original_quote for c in result.answer.claims} == {restriction, CHANNEL}
    stopped(ask("个人" + question, restriction + CHANNEL))
    stopped(ask(question, restriction + CHANNEL), "MISSING_OBJECT")


def test_ceiling_does_not_prove_an_application_requirement():
    cap = "补助最高不超过800元。"
    assert ask("补助封顶金额是多少", cap).answer.verified
    stopped(ask("补助申请需要预约面谈吗", cap))


def test_combined_question_requires_both_the_rule_and_the_account():
    question = "补助上限和收款账户分别是什么"
    stopped(ask(question, RULE))
    stopped(ask(question, ACCOUNT))
    answer = ask(question, RULE + ACCOUNT).answer
    assert answer.verified and {claim.original_quote for claim in answer.claims} == {RULE, ACCOUNT}


def test_payment_channel_does_not_establish_an_account_or_time():
    stopped(ask("补助发放方式和到账时间分别是什么", RULE + CHANNEL))
    stopped(ask("补助发放至哪个账户", RULE + CHANNEL))
    stopped(ask("补助何时到账", RULE + ISSUE))
    stopped(ask("补助上限多少", ACCOUNT))
    stopped(ask("补助多久可以领取"))
    stopped(ask("补助能以现金发放吗"))
    stopped(ask("补助可以转给别人吗"))


@pytest.mark.parametrize(("question", "second"), [
    ("补助发放方式和时间分别是什么", ISSUE),
    ("补助怎么算、怎么发", RULE),
    ("补助金额和发放方式", RULE),
])
def test_compound_request_cannot_be_answered_with_just_the_channel(question, second):
    stopped(ask(question, CHANNEL))
    answer = ask(question, CHANNEL + second).answer
    assert answer.verified and {claim.original_quote for claim in answer.claims} == {CHANNEL, second}


def test_frequency_is_not_a_rate_or_a_processing_time():
    stopped(ask("补助能发几次"))
    frequency = "补助分两次发放。"
    answer = ask("补助发放频次是怎样的", RULE + frequency).answer
    assert answer.verified and [claim.original_quote for claim in answer.claims] == [frequency]


@pytest.mark.parametrize("question", ["补助如何计算", "帮我看看补助怎么算", "补助的比例和上限是多少", "补助最高能领多少钱"])
def test_abstract_payment_rule_does_not_require_a_personal_base(question):
    answer = ask(question).answer
    assert answer.verified and not answer.calculations
    assert [claim.original_quote for claim in answer.claims] == [RULE]


@pytest.mark.parametrize("question", [
    "我能拿到多少补助", "补助我可以领多少钱", "补助实发金额是多少", "我能得到多少补助", "我的补助是多少",
    "我实际到账多少补助", "补助我能到手多少钱", "请算一下我的补助", "核算补助金额",
])
def test_personal_amount_needs_an_approved_base(question):
    result = ask(question)
    stopped(result, "MISSING_PARAMETER")
    assert "subsidy" in result.plan.intents and not result.retrieval.context


def test_service_name_supplies_topic_but_never_the_personal_amount_or_rule():
    question = "我能领到多少钱"
    service = "古树养护补助"
    stopped(ask(question, service=service), "MISSING_PARAMETER")
    approved = "核定费用为300元，" + question
    stopped(ask(approved, TERM, service=service))
    answer = ask(approved, service=service).answer
    assert answer.verified and answer.calculations[0]["result"] == "54.00"
    assert answer.calculations[0]["original_quote"] == RULE


def test_amount_and_account_require_a_rule_and_an_unconditional_destination():
    amount = "核定费用300元，能领多少补助"
    both = amount + "，打到哪张卡"
    stopped(ask(both, RULE))
    stopped(ask(both, RULE + "补助按申请人所在地区发放至社保卡。"))
    for question in (amount, both):
        answer = ask(question, RULE + ACCOUNT + TIMING).answer
        assert answer.verified and answer.calculations[0]["result"] == "54.00"
        assert (ACCOUNT in answer.answer) == (question == both)


@pytest.mark.parametrize("question", [
    "按办理时限推算，具体哪一天能办结", "办理时限的最后一天是几号", "办理时限对应的具体截止日是哪天",
    "办理时限截止到哪一天", "办理时限对应的日期是几号", "按办理时限，算到哪天",
])
def test_duration_does_not_answer_a_request_for_a_date(question):
    stopped(ask(question), "MISSING_PARAMETER")
    dated = "2026年5月6日受理，" + question
    stopped(ask(dated), "CALENDAR_UNAVAILABLE")
    answer = ask(dated, calendar=CALENDAR).answer
    assert answer.verified and answer.calculations[0]["result"] == "2026-05-09"
    assert answer.calculations[0]["original_quote"] == TERM


def test_duration_needs_neither_a_calendar_nor_an_acceptance_date():
    answer = ask("受理后几个工作日办结").answer
    assert answer.verified and not answer.calculations
    assert [claim.original_quote for claim in answer.claims] == [TERM]


def test_date_requires_a_counting_rule_even_with_a_calendar():
    question = "2026年5月6日受理，办理时限的最后一天是几号"
    stopped(ask(question, "办理时限为2个工作日。", calendar=CALENDAR))


def test_request_to_calculate_a_benefit_deadline_is_not_a_request_for_money():
    question = "2026年5月6日受理，请算一下办理时限的最后一天是几号"
    result = ask(question, service="古树养护补助", calendar=CALENDAR)
    assert result.answer.verified and result.answer.calculations[0]["result"] == "2026-05-09"
    assert "subsidy" not in result.plan.intents


@pytest.mark.parametrize("question", ["补助在哪个网点办理", "补助能到哪个银行", "补助怎样到账", "补助需要预约吗",
                                      "补助在什么时间入账", "补助是否由学校代为申报", "补助如何获得"])
def test_an_unrequested_formula_is_not_evidence_for_a_different_question(question):
    stopped(ask(question, RULE))


@pytest.mark.parametrize("question", ["补助会发多少", "补助预计可以发放多少钱", "请算一份个人补助", "估算能给多少补助"])
def test_payout_language_requires_an_exact_base(question):
    stopped(ask(question), "MISSING_PARAMETER")


def test_benefit_deadline_is_distinct_from_payout_despite_a_generic_benefit_noun():
    result = ask("补助于2026年5月6日受理，最晚哪天办结", calendar=CALENDAR)
    assert result.answer.verified and result.answer.calculations[0]["result"] == "2026-05-09"
    assert "subsidy" not in result.plan.intents
