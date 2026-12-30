from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Block, Document, Locator, Options, Parsed, Query
from rag_app.core.pipeline import Workbench
from rag_app.core.query import tokenize, understand

TODAY = date(2026, 3, 1)
PAST = date(2025, 5, 31)
QUESTION = "滨泽区栈桥翻修申请材料有哪些？"


def policy(key, start, material, **version):
    text = f"栈桥翻修申请材料为{material}。"
    doc = Document(
        document_id=key, document_family_id="harbor", document_version=key,
        document_number=f"泽港〔{start.year}〕38号", title="滨泽区栈桥翻修指南",
        service_item="栈桥翻修", region="滨泽区", aliases=("栈修",),
        source_hash=sha256(text.encode()).hexdigest(), effective_from=start, **version,
    )
    return Parsed(document=doc, blocks=(Block(
        block_id="materials", original_text=text, locator=Locator(page_number=2),
    ),))


@pytest.fixture(scope="module")
def bench():
    return Workbench((
        policy("old", date(2023, 6, 1), "预算书", effective_to=PAST, status="DEPRECATED"),
        policy("new", date(2025, 6, 1), "测绘图", supersedes="old"),
    ), today=TODAY)


@pytest.mark.parametrize("pair", ["现行政策和2025年5月31日", "2025年5月31日与现行政策"])
def test_compare_current_and_past_in_either_order(bench, pair):
    result = bench.ask(Query(question=f"比较{pair}，{QUESTION}"))
    assert result.answer.verified
    assert {(c.document_id, c.effective_date) for c in result.answer.claims} == {("old", PAST), ("new", TODAY)}


@pytest.mark.parametrize(("phrase", "day"), [
    ("去年3月1日的", date(2025, 3, 1)), ("前年2月29日的", date(2024, 2, 29)),
    ("昨天的", date(2026, 2, 28)), ("不要查2025年5月31日，只查现行政策。", TODAY),
    ("不看去年3月1日，只看今天的", TODAY),
])
def test_only_requested_snapshot_contributes(bench, phrase, day):
    result = bench.ask(Query(question=phrase + QUESTION))
    expected = "new" if day > PAST else "old"
    assert result.answer.verified
    assert [(c.document_id, c.effective_date) for c in result.answer.claims] == [(expected, day)]
    assert "quantity" not in result.plan.entities


@pytest.mark.parametrize(("prefix", "filters"), [
    ("按现行政策，", {"as_of": PAST}), ("按今天的现行政策，", {"as_of": PAST}),
    ("不要历史政策，只看今天，", {"as_of": PAST}), ("现行政策，", {"compare_dates": (date(2024, 1, 1), PAST)}),
    ("按现行政策，2025年5月31日的", {}), ("去年2月29日的", {}), ("去年的", {}),
])
def test_conflicting_or_uncertain_time_stops_before_search(bench, prefix, filters):
    result = bench.ask(Query(question=prefix + QUESTION, **filters))
    assert result.answer.status == "clarify" and not result.answer.claims
    assert not result.retrieval.trace["dense"] and not result.retrieval.trace["bm25"]


def test_relative_dates_require_a_clock_and_current_picker_may_agree(bench):
    plan = understand(Query(question="去年3月1日的" + QUESTION), bench.documents, Options())
    assert plan.clarify == "MISSING_TIME"
    assert bench.ask(Query(question="按今天的政策，" + QUESTION, as_of=TODAY)).answer.verified


@pytest.mark.parametrize("prefix", ["北", "请查北", "根据北"])
def test_unknown_issuer_cannot_match_a_known_suffix(bench, prefix):
    question = "泽港［２０２５］３８号第２页的申请材料？"
    unknown = bench.ask(Query(question=prefix + question))
    assert unknown.plan.entities["unmatched_source"] and not unknown.plan.sources
    assert not unknown.answer.claims and not unknown.retrieval.context
    assert bench.ask(Query(question="根据" + question)).answer.verified


@pytest.mark.parametrize("prefix", ["按滨泽区", "滨泽区", "根据滨泽区", "申请人问，查阅滨泽区"])
def test_document_number_after_its_full_district_is_unambiguous(bench, prefix):
    result = bench.ask(Query(question=prefix + "泽港〔2025〕38号第２页的申请材料？"))
    assert result.plan.sources == ("new",)
    assert result.plan.query.region == "滨泽区"
    assert result.answer.verified and "测绘图" in result.answer.answer


@pytest.mark.parametrize("prefix", ["按西滨泽区", "北滨泽区", "根据滨泽区北", "按滨泽", "按远岸区"])
def test_partial_or_other_district_does_not_authorize_an_issuer(bench, prefix):
    result = bench.ask(Query(question=prefix + "泽港〔2025〕38号第2页的申请材料？"))
    assert not result.answer.claims and not result.retrieval.context


@pytest.mark.parametrize(("field", "before", "after"), [
    ("工作压力", "多于5 kPa", "少于5 kPa"), ("工作压力", "不多于5 kPa", "不少于5 kPa"),
    ("额定电压", "3 kV", "3 mV"), ("额定电压", "3 mV", "3 MV"),
    ("额定功率", "3 mW", "3 MW"), ("推力", "3 kN", "3 MN"),
    ("额定电压", "3.5 kV", "3 kV"), ("额定电压", "3 kV和5 mV", "3 mV和5 kV"),
])
def test_rewrite_cannot_change_quantity_unit_or_comparison(field, before, after):
    question = f"Z70的{field}是否{before}？"
    plan = understand(Query(question=question, domain="equipment"), (), Options(),
                      rewriter=lambda q: q.replace(before, after))
    assert plan.variants == (question,) and plan.rewrite_reason == "protected_change"


def test_rewriting_an_attribute_keeps_the_relative_date_and_measurement_separate():
    query = Query(question="Z70去年3月1日的噪音是否少于５ dB？", domain="equipment")
    plan = understand(query, (), Options(), today=TODAY)
    assert plan.query.as_of == date(2025, 3, 1)
    assert plan.entities["quantity"] == ("5",) and plan.entities["unit"] == ("dB",)
    assert plan.variants == (query.question, "Z70去年3月1日的噪声是否少于5dB?")
    altered = understand(query, (), Options(), today=TODAY, rewriter=lambda q: q.replace("去年", "今年"))
    assert altered.variants == (query.question,)


def test_only_distinct_rewrites_reach_retrieval(bench):
    result = bench.ask(Query(question=QUESTION))
    assert result.plan.variants == (QUESTION,) and len(result.retrieval.trace["variants"]) == 1
    for query in (Query(question="滨泽栈修要啥材料？"), Query(question="那申请材料呢？", history=(QUESTION,))):
        plan = bench.ask(query).plan
        assert plan.variants[0] == query.question and "栈桥翻修" in plan.variants[1]
    assert tokenize("3 mV", "equipment") != tokenize("3 MV", "equipment")
    query = Query(question="Z70的额定电压是３ 千伏吗？", domain="equipment")
    plan = understand(query, (), Options(), rewriter=lambda q: q.replace("３ 千伏吗？", "3 kV吗?"))
    assert plan.entities["unit"] == ("kV",) and plan.entities["quantity"] == ("3",)
    assert plan.variants == (query.question,)


@pytest.mark.parametrize("ask", ["实际补贴多少？", "补助多少钱", "补贴多少呢？"])
def test_colloquial_subsidy_uses_a_distinct_amount_query(bench, ask):
    question = "滨泽区栈桥翻修核定费用为１２０.５０元，" + ask
    plan = understand(Query(question=question), bench.documents, Options(), today=TODAY)
    assert plan.rewrite_reason == "rewritten"
    original, expanded = plan.variants
    assert original == question
    assert "120.50元" in expanded and "金额是多少" in expanded
    assert "subsidy" in plan.intents


@pytest.mark.parametrize("ask", ["补贴多少个月", "补助多少人", "补贴多少次", "补贴多少比例"])
def test_subsidy_counts_and_ratios_are_not_money(bench, ask):
    question = f"滨泽区栈桥翻修{ask}？"
    plan = understand(Query(question=question), bench.documents, Options(), today=TODAY)
    assert plan.variants == (question,)
