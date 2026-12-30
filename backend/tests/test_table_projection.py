from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.answer import generate, verify_answer
from rag_app.core.chunking import chunks
from rag_app.core.models import Document, Hit, Locator, Options, Parsed, Plan, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench
from rag_app.core.selection import select_context
from rag_app.core.tables import Layout

TODAY = date(2026, 1, 1)
HEADER = ("型号", "额定电压（V）", "重量（kg）")
SHORT = ("型号", "额定电压", "重量")
HTML = """<section><table><caption>表1 受理期限</caption>
<tr><th>业务</th><th>期限（天）</th></tr>
<tr><td>换领</td><td>5</td></tr><tr><td>补领</td><td>8</td></tr>
</table>注：逾期不予受理。</section>""".encode()
PARENT = "表1 受理期限\n业务 | 期限（天）\n换领 | 5\n补领 | 8\n注：逾期不予受理。"


def document(raw, domain):
    return Document(
        document_id="guide", document_family_id="guide", document_number="G-1",
        document_version="1", source_hash=sha256(raw).hexdigest(), domain=domain,
        title="参考指南", filename="guide.html", effective_from=TODAY,
    )


def sheet(repeat, voltage):
    layout = Layout()
    layout.table([HEADER, ("T51", "120", "24")], Locator(page_number=1),
                 title="表1 参数", positions=(0.1, 0.4, 0.7))
    rows = [("T51-Pro", voltage, "32")]
    if repeat:
        rows.insert(0, repeat)
    layout.table(rows, Locator(page_number=2), title="表1 参数（续）", positions=(0.1, 0.4, 0.7))
    blocks = layout.finish()
    raw = "\n".join(b.original_text for b in blocks).encode()
    return Parsed(document=document(raw, "equipment"), blocks=blocks)


@pytest.mark.parametrize(("repeat", "cell", "page"), [
    (SHORT, "380V", 2),
    (SHORT, "380V", None),
    (("型号", "额定电压（V）", "重量"), "380", 2),
    (HEADER, "380", 2),
    (SHORT, "380", None),
    (None, "380", None),
])
def test_continuation_quotes_only_lines_printed_on_the_cited_page(repeat, cell, page):
    source = sheet(repeat, cell)
    bench = Workbench((source,), today=TODAY, options=Options(mode="bm25"))
    query = Query(question="T51-Pro的额定电压是多少？", domain="equipment", page_number=page)
    result = bench.ask(query)
    assert result.answer.verified
    row, = (c for c in result.answer.claims if c.support == "table")
    assert (row.value, row.unit, row.locator.page_number) == ("380", "V", 2)
    assert row.original_quote.endswith(f"T51-Pro | {cell} | 32")
    for claim in result.answer.claims:
        lines = {b.original_text for b in source.blocks if b.locator.page_number == claim.locator.page_number}
        assert set(claim.original_quote.splitlines()) <= lines
    if repeat == HEADER:
        assert row.original_quote.startswith(" | ".join(HEADER))
    elif cell == "380" and page is None:
        assert any(c.original_quote == " | ".join(HEADER) and c.locator.page_number == 1
                   for c in result.answer.claims)


def test_an_inherited_header_cannot_be_reinserted_into_a_verified_quote():
    source = sheet(SHORT, "380V")
    bench = Workbench((source,), today=TODAY, options=Options(mode="bm25"))
    result = bench.ask(Query(question="T51-Pro的额定电压是多少？", domain="equipment", page_number=2))
    claim, = result.answer.claims
    forged = claim.model_copy(update={"original_quote": " | ".join(HEADER) + "\nT51-Pro | 380V | 32"})
    answer = result.answer.model_copy(update={"claims": (forged,)})
    assert not verify_answer(answer, result.plan, result.retrieval.context, (source.document,), today=TODAY).verified


def test_pinned_row_cannot_get_a_unit_from_metadata_alone():
    source = sheet(SHORT, "380")
    bench = Workbench((source,), today=TODAY, options=Options(mode="bm25"))
    result = bench.ask(Query(question="T51-Pro的额定电压是多少？", domain="equipment", page_number=2))
    item, = result.retrieval.context
    forged = item.chunk.model_copy(update={"repeated_units": ("", "V", "kg")})
    context = (item.model_copy(update={"chunk": forged}),)
    answer = generate(result.plan, context, (source.document,), Options(), today=TODAY)
    assert answer.status == "refused" and not answer.claims


def single_page():
    source = parse_document(document(HTML, "civic"), HTML)
    request = Query(question="受理期限")
    plan = Plan(query=request, normalized=request.question, variants=(request.question,))
    return chunks(source), plan


@pytest.mark.parametrize("lead", [0, 1, 2])
@pytest.mark.parametrize("budget", [42, 6000])
def test_single_page_parent_fits_one_copy_of_each_line_in_any_hit_order(lead, budget):
    pieces, plan = single_page()
    pieces = tuple(c.model_copy(update={"parent_text": "其他页内容"}) for c in pieces)
    hits = tuple(Hit(chunk=c, score=1) for c in (*pieces[lead:], *pieces[:lead]))
    context, excluded = select_context(hits, plan, Options(max_chars=budget), chunks=pieces)
    item, = context
    assert item.text == PARENT
    assert [c.original_text for c in item.members] == ["换领 | 5", "补领 | 8", "注：逾期不予受理。"]
    assert [entry["reason"] for entry in excluded] == ["duplicate_parent", "duplicate_parent"]


def test_single_page_compaction_never_imports_rejected_rows():
    pieces, plan = single_page()
    hits = tuple(Hit(chunk=c, score=1, rerank_score=score) for c, score in zip(pieces, (1, 0, 1), strict=True))
    context, _ = select_context(hits, plan, Options(max_chars=42, threshold=.5), chunks=pieces)
    item, = context
    assert item.text == PARENT.replace("\n补领 | 8", "")
    assert {c.block_id for c in item.members} == {pieces[0].block_id, pieces[-1].block_id}


def test_single_page_claims_require_matching_title_headers_rows_and_note_origins():
    pieces, plan = single_page()
    plan = plan.model_copy(update={"required": ("期限",)})
    context, _ = select_context((Hit(chunk=pieces[0], score=1),), plan, Options(max_chars=42), chunks=pieces)
    item, = context
    first, second, note = item.members
    answer = generate(plan, context, (first.document,), Options(), today=TODAY)
    assert answer.verified
    assert {(c.chunk_id, c.value) for c in answer.claims} == {
        (first.chunk_id, "5"), (second.chunk_id, "8"), (note.chunk_id, "注：逾期不予受理。"),
    }
    for change in (
        {"table_title": "表2 承诺期限"},
        {"printed_header": "业务 | 期限（小时）"},
        {"char_range": None},
        {"original_text": "补领 | 3"},
        {"footnotes": ()},
        {"locator": second.locator.model_copy(update={"table_id": "other"})},
        {"locator": second.locator.model_copy(update={"page_number": 2})},
        {"locator": second.locator.model_copy(update={"sheet_name": "另一张表"})},
    ):
        altered = item.model_copy(update={"members": (first, second.model_copy(update=change), note)})
        rejected = generate(plan, (altered,), (first.document,), Options(), today=TODAY)
        assert rejected.status == "refused" and not rejected.claims, change
