from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Block, Document, Locator, Options, Parsed, Query
from rag_app.core.pipeline import Workbench
from rag_app.core.query import understand

TODAY = date(2026, 1, 1)
YESTERDAY = date(2025, 12, 31)
BOTH = (YESTERDAY, TODAY)
QUESTION = "清源区路灯修缮申请材料有哪些？"
NUMBER = "清养〔2026〕17号第2页的申请材料有哪些？"


@pytest.fixture(scope="module")
def bench():
    def policy(key, start, material, **version):
        text = f"路灯修缮申请材料为{material}。"
        doc = Document(
            document_id=key, document_family_id="lights", document_version=key,
            document_number=f"清养〔{start.year}〕17号", title="清源区路灯修缮指南",
            service_item="路灯修缮", region="清源区", effective_from=start,
            source_hash=sha256(text.encode()).hexdigest(), **version,
        )
        block = Block(block_id="form", original_text=text, locator=Locator(page_number=2))
        return Parsed(document=doc, blocks=(block,))

    return Workbench((
        policy("prior", date(2024, 1, 1), "登记表", effective_to=YESTERDAY, status="DEPRECATED"),
        policy("current", TODAY, "现场照片", supersedes="prior"),
    ), today=TODAY)


@pytest.mark.parametrize(("phrase", "filters"), [
    ("不要查现行政策", {}), ("不要按今天的政策", {}), ("当前政策不用查", {}),
    ("不要用今天的政策", {}), ("别用今年的规定", {}), ("只用历史版本", {}),
    ("不要使用现行规定", {}), ("不用依据最新政策", {}), ("今天的政策不要用", {}),
    ("不要适用去年12月的规定", {"as_of": YESTERDAY}),
    ("不查今年", {}), ("不要按昨天的政策", {"as_of": YESTERDAY}),
    ("不要查去年12月31日", {"as_of": YESTERDAY}), ("排除去年12月", {"as_of": YESTERDAY}),
    ("不要历史政策", {"as_of": YESTERDAY}), ("别查昨天，只看去年12月31日", {}),
    ("不查昨天，去年12月31日受理", {}), ("只看今天", {"compare_dates": BOTH}),
    ("只看昨天", {"compare_dates": BOTH}), ("不要历史政策，只看今天", {"compare_dates": BOTH}),
    ("不要今天的政策，只看昨天", {"compare_dates": BOTH}),
    ("比较昨天和今天，不查去年", {}), ("只查今天的政策", {"as_of": YESTERDAY}),
    ("别查昨天和今天", {}), ("不要看今天和昨天", {}),
    ("昨天和前天都不用查", {"as_of": YESTERDAY}),
    ("只看历史政策", {"as_of": TODAY}),
])
def test_inconsistent_dates_stop_before_retrieval(bench, phrase, filters):
    result = bench.ask(Query(question=phrase + "，" + QUESTION, **filters))
    assert result.answer.status == "clarify"
    assert result.answer.reason_code in {"MISSING_TIME", "AMBIGUOUS_SCOPE"}
    assert not result.answer.claims and not result.answer.citations
    assert not result.retrieval.context
    assert not result.retrieval.trace["dense"] and not result.retrieval.trace["bm25"]


@pytest.mark.parametrize(("phrase", "filters", "expected"), [
    ("不要现行政策，只查去年12月31日", {}, YESTERDAY),
    ("不要按今天的政策", {"as_of": YESTERDAY}, YESTERDAY),
    ("不查昨天，只查今天", {}, TODAY),
    ("不查去年11月", {"as_of": YESTERDAY}, YESTERDAY),
    ("不查去年12月30日的旧版，只查昨天", {}, YESTERDAY),
    ("只看历史政策", {"as_of": YESTERDAY}, YESTERDAY),
    ("不查去年11月及前天，只看昨天", {}, YESTERDAY),
    ("不要历史政策", {}, TODAY),
    ("别用昨天的规定，只用今天", {}, TODAY),
    ("不要使用今天的政策，只查昨天", {}, YESTERDAY),
    ("别依据现行规定", {"as_of": YESTERDAY}, YESTERDAY),
    ("仅使用现行规定", {}, TODAY),
    ("只看今日", {"as_of": TODAY}, TODAY),
])
def test_allowed_day_keeps_its_own_evidence(bench, phrase, filters, expected):
    result = bench.ask(Query(question=phrase + "，" + QUESTION, **filters))
    assert result.answer.verified
    key = "current" if expected == TODAY else "prior"
    assert [(c.document_id, c.effective_date) for c in result.answer.claims] == [(key, expected)]


@pytest.mark.parametrize(("phrase", "selected"), [
    ("比较今天和去年12月31日", BOTH),
    ("只看昨天与今天", ()),
])
def test_comparison_matches_both_requested_dates(bench, phrase, selected):
    result = bench.ask(Query(question=phrase + "，" + QUESTION, compare_dates=selected))
    assert result.answer.verified
    assert {(c.document_id, c.effective_date) for c in result.answer.claims} == {
        ("prior", YESTERDAY), ("current", TODAY),
    }


def test_history_only_accepts_two_prior_dates(bench):
    dates = (date(2024, 7, 1), YESTERDAY)
    result = bench.ask(Query(question="只看历史政策，" + QUESTION, compare_dates=dates))
    assert result.answer.verified
    assert {(c.document_id, c.effective_date) for c in result.answer.claims} == {("prior", day) for day in dates}


@pytest.mark.parametrize("lead", ["麻烦查一下", "查询一下", "请查一下", "请查询一下清源区", "帮我查下清源区"])
def test_polite_request_keeps_the_exact_document_and_page(bench, lead):
    result = bench.ask(Query(question=lead + NUMBER))
    assert result.plan.sources == ("current",) and result.plan.rewrite_reason == "exact_source"
    assert result.answer.verified and "现场照片" in result.answer.answer
    assert [(c.document_id, c.locator.page_number) for c in result.answer.claims] == [("current", 2)]


@pytest.mark.parametrize("lead", ["麻烦查一下北", "请查一下清源", "查询一下东清源区", "请查一下清源区北"])
def test_request_lead_cannot_hide_an_unknown_issuer_or_district(bench, lead):
    result = bench.ask(Query(question=lead + NUMBER))
    assert result.plan.entities["unmatched_source"] and not result.plan.sources
    assert not result.answer.claims and not result.retrieval.context


@pytest.mark.parametrize(("question", "before", "after"), [
    ("X63的额定电压是否在4 kV以内？", "以内", "以外"),
    ("X63的额定电压是否在4 kV以外？", "以外", "以内"),
    ("X63的额定电压是否在4 kV之内？", "之内", "之外"),
    ("X63的额定电压是否在4 kV以外？", "以外", ""),
    ("别查昨天，X63的额定电压是多少？", "别查昨天", "查昨天"),
    ("只看今天，X63的额定电压是多少？", "只看今天", "看今天"),
])
def test_rewrite_keeps_the_bound_and_time_restrictions(question, before, after):
    query = Query(question=question, domain="equipment")
    plan = understand(query, (), Options(), today=TODAY, rewriter=lambda q: q.replace(before, after))
    assert plan.variants == (question,) and plan.rewrite_reason == "protected_change"


def test_rewrite_may_rephrase_an_attribute_within_the_same_bound():
    query = Query(question="X63的噪音是否在40 dB以内？", domain="equipment")
    plan = understand(query, (), Options())
    assert plan.variants == (query.question, "X63的噪声是否在40dB以内?")


def test_date_conflict_prompt_identifies_the_filter_to_change(bench):
    result = bench.ask(Query(question="不要用昨天的政策，" + QUESTION, as_of=YESTERDAY))
    assert result.answer.reason_code == "AMBIGUOUS_SCOPE"
    assert "日期" in result.answer.answer
    assert not result.retrieval.candidates and not result.answer.claims
