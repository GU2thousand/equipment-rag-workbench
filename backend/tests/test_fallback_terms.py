from datetime import date
from hashlib import sha256
from unittest.mock import patch

import pytest

from rag_app.core.models import Document, Options, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench
from rag_app.core.query import tokenize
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
