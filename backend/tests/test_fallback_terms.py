from datetime import date
from hashlib import sha256
from unittest.mock import patch

import pytest

from rag_app.core.models import Document, Options, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench
from rag_app.core.query import tokenize, understand
from rag_app.core.vectors import LocalEmbedder


@pytest.mark.parametrize("body", ["受理后3个工作日办结。", "受理后12个工作日内办结。", "5工作日办结。"])
@pytest.mark.parametrize("strategy", ["title", "parent"])
def test_lexical_fallback_can_find_a_processing_time_without_the_column_title(body, strategy):
    data = body.encode()
    doc = Document(
        document_id="market", document_family_id="street", document_version="1",
        title="河湾区市集登记", document_number="河字7号", filename="market.txt",
        service_item="市集登记", region="河湾区", effective_from=date(2024, 9, 1),
        source_hash=sha256(data).hexdigest(),
    )
    embedder = LocalEmbedder()
    bench = Workbench((parse_document(doc, data),), today=date(2026, 7, 8),
                      embedder=embedder, options=Options(strategy=strategy))
    with patch.object(embedder, "embed", side_effect=TimeoutError):
        result = bench.ask(Query(question="河湾区市集登记的办理时限是多少？"))
    assert result.retrieval.degraded == ("DENSE_TIMEOUT",)
    assert result.retrieval.trace["bm25"] and not result.retrieval.trace["dense"]
    assert result.answer.verified and body in result.answer.answer


@pytest.mark.parametrize("text", ["工作日接待。", "受理后3个工作日内补交材料。", "受理后等待通知。"])
def test_opening_hours_and_filing_windows_are_not_completion_times(text):
    assert "办理时限" not in tokenize(text, "civic")
    assert "办理时限" not in tokenize("10个工作日内办结", "equipment")


def award_policy(rule):
    data = rule.encode()
    doc = Document(
        document_id="ride", document_family_id="cycling", document_version="1",
        title="河湾区骑行奖励说明", document_number="河字8号", filename="ride.txt",
        service_item="骑行奖励", region="河湾区", effective_from=date(2024, 9, 1),
        source_hash=sha256(data).hexdigest(),
    )
    return Workbench((parse_document(doc, data),), today=date(2026, 7, 8),
                     options=Options(mode="bm25", strategy="parent"))


@pytest.mark.parametrize("ask", ["能换钱吗", "能换成钱不", "可以兑换现金吗", "可否兑成现金"])
def test_colloquial_exchange_question_requires_its_matching_rule(ask):
    bench = award_policy("现金兑换不予受理。")
    result = bench.ask(Query(question=f"河湾区骑行奖励{ask}？"))
    assert result.answer.verified and "现金兑换不予受理" in result.answer.answer
    assert result.retrieval.trace["bm25"]


@pytest.mark.parametrize("other", ["可以兑换礼物。", "可以用现金支付。", "可以更换车辆。"])
def test_unrelated_terms_do_not_establish_convertibility(other):
    result = award_policy(other).ask(Query(question="河湾区骑行奖励可以兑换现金吗？"))
    assert result.answer.status == "refused" and not result.answer.claims


def test_rewriting_an_exchange_keeps_the_requested_benefit():
    bench = award_policy("现金兑换不予受理。")
    query = Query(question="河湾区骑行奖励能换钱吗？")
    for target, count in [("兑换现金", 2), ("兑换礼物", 1), ("不兑换现金", 1)]:
        plan = understand(query, bench.documents, Options(), today=bench.today,
                          rewriter=lambda q, term=target: q.replace("换钱", term))
        assert len(plan.variants) == count and plan.variants[0] == query.question
