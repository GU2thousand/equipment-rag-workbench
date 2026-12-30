from datetime import date

import pytest
from rag_app.core.answer import generate
from rag_app.core.chunking import chunks
from rag_app.core.models import Block, Hit, Locator, Options, Parsed, Query
from rag_app.core.pipeline import Workbench
from rag_app.core.selection import select_context
from rag_app.core.tables import Layout

from evaluation.civic_scoring import score
from evaluation.tests.test_civic_scoring import CASE, DOC, run

TODAY = date(2026, 6, 1)
HEADER = "项目 | 办理时限（工作日）"
NOTE = "注：临时搭建不予受理。"
TABLE = f"{HEADER}\n续期 | 3\n首次申请 | 5\n{NOTE}"
SENTENCE = "Z70净重为4kg，额定功率为7W。"


def group(quote, **where):
    return {"any_of": [{"document_id": DOC.document_id, "quote": quote, **where}]}


def replace_context(result, **changes):
    (item,) = result.retrieval.context
    retrieval = result.retrieval.model_copy(update={"context": (item.model_copy(update=changes),)})
    return result.model_copy(update={"retrieval": retrieval})


@pytest.fixture
def table():
    doc = DOC.model_copy(update={"effective_from": date(2025, 1, 1)})
    layout = Layout()
    layout.table(
        [("项目", "办理时限（工作日）"), ("续期", "3")],
        Locator(page_number=1),
        title="表1 时限",
        positions=(0.1, 0.6),
    )
    layout.table(
        [("项目", "办理时限"), ("首次申请", "5")],
        Locator(page_number=2),
        title="表1 时限（续）",
        positions=(0.1, 0.6),
    )
    layout.text(NOTE, Locator(page_number=2))
    pieces = chunks(Parsed(document=doc, blocks=layout.finish()))
    hit = Hit(chunk=pieces[1], score=1)
    plan = run().plan.model_copy(update={"required": ("办理时限",)})
    expanded, _ = select_context((hit,), plan, Options(), chunks=pieces)
    context, _ = select_context((hit,), plan, Options(max_chars=len(TABLE)), chunks=pieces)
    assert context[0].text == TABLE and context[0].members == expanded[0].members
    answer = generate(plan, expanded, (doc,), Options(), today=TODAY)
    result = run(answer, chunks=(hit.chunk,), context=context).model_copy(update={"plan": plan})
    case = dict(
        CASE,
        gold_answer_points=["3工作日", "5工作日", NOTE],
        required_evidence_groups=[
            group("续期 | 3", page_number=1),
            group(f"{HEADER}\n首次申请 | 5", page_number=2),
            group(HEADER, page_number=1, row=1),
            group(NOTE, page_number=2),
        ],
    )
    return case, result, {c.chunk_id: c for c in pieces}


def test_compact_table_preserves_each_source_without_promotion_in_retrieval(table):
    case, result, index = table
    for catalog in (None, index):
        row = score(case, result, chunks=catalog)
        assert row["correct"]
        assert row["checks"]["supported"] == row["checks"]["bindings"] == 4
        assert row["retrieval"]["final"]["first_ranks"] == [None, 1, None, None]


@pytest.mark.parametrize(
    "text",
    [
        TABLE.replace("首次申请 | 5\n", ""),
        TABLE.replace("3", "9"),
        TABLE.replace(" | ", "|"),
        TABLE.replace(NOTE, ""),
        TABLE + "\n一律免审。",
    ],
)
def test_altered_projection_cannot_expose_hidden_rows(table, text):
    case, result, _ = table
    row = score(case, replace_context(result, text=text))
    assert not row["correct"]
    assert not row["checks"]["context"][1]
    assert not row["checks"]["citations"][1]


@pytest.mark.parametrize("change", ["anchor", "identity", "block", "parent", "source", "hidden_note", "page"])
def test_projection_requires_unchanged_physical_members(table, change):
    case, result, index = table
    (item,) = result.retrieval.context
    first, second, header, note = item.members
    updates = {
        "anchor": {"chunk": first.model_copy(update={"chunk_id": "absent"})},
        "identity": {"members": (first.model_copy(update={"chunk_id": note.chunk_id}), second, header, note)},
        "block": {"members": (first.model_copy(update={"block_id": note.block_id}), second, header, note)},
        "parent": {"members": (first.model_copy(update={"parent_id": "other"}), second, header, note)},
        "source": {"members": (first, second, header.model_copy(update={"original_text": "伪造"}), note)},
        "hidden_note": {"members": (first, second, header)},
        "page": {"members": (first.model_copy(update={"locator": second.locator}), second, header, note)},
    }
    row = score(case, replace_context(result, **updates[change]), chunks=index if change == "page" else None)
    assert not row["correct"]
    assert not row["checks"]["context"][1]


def test_a_visible_row_does_not_validate_an_inconsistent_projection(table):
    case, result, _ = table
    first, second, header, note = result.retrieval.context[0].members
    stale = first.model_copy(update={"original_text": "续期 | 9"})
    altered = replace_context(result, members=(stale, second, header, note), text=second.text)
    assert not score(case, altered)["checks"]["context"][1]
    pinned = result.plan.query.model_copy(update={"page_number": 2})
    plan = result.plan.model_copy(update={"query": pinned})
    assert not score(case, result.model_copy(update={"plan": plan}))["correct"]


def test_hidden_note_is_not_a_visible_member_even_if_listed_in_metadata(table):
    case, result, _ = table
    _, second, _, note = result.retrieval.context[0].members
    hidden = second.model_copy(update={"text": second.text.removesuffix("\n" + NOTE)})
    truncated = replace_context(result, chunk=hidden, members=(hidden, note), text=hidden.text)
    retrieval = truncated.retrieval.model_copy(update={"candidates": ()})
    scored = score(case, truncated.model_copy(update={"retrieval": retrieval}))
    assert not scored["checks"]["context"][-1]


def test_expanded_parent_must_match_the_index_too(table):
    case, result, index = table
    first, second, header, note = result.retrieval.context[0].members
    expanded = "\n".join(c.text for c in (first, second, header, note))
    full = replace_context(result, text=expanded)
    assert score(case, full, chunks=index)["correct"]
    stale = first.model_copy(update={"block_id": "substitute"})
    altered = replace_context(full, members=(stale, second, header, note))
    assert not score(case, altered, chunks=index)["correct"]


def test_column_header_cannot_be_the_subject_of_a_row(table):
    case, result, _ = table
    claims = result.answer.claims
    first = next(c for c in claims if c.object == "续期")
    wrong = first.model_copy(update={"object": "项目", "text": first.text.replace("续期", "项目")})
    answer = result.answer.model_copy(
        update={
            "claims": tuple(wrong if c == first else c for c in claims),
            "answer": result.answer.answer.replace(first.text, wrong.text),
        }
    )
    assert not score(case, result.model_copy(update={"answer": answer}))["correct"]


def test_compact_row_cannot_supply_its_inherited_note(table):
    case, result, _ = table
    claims = result.answer.claims
    row = next(c for c in claims if c.object == "首次申请")
    bad = tuple(
        c.model_copy(update={"locator": row.locator, "chunk_id": row.chunk_id})
        if c.original_quote == NOTE
        else c
        for c in claims
    )
    answer = result.answer.model_copy(update={"claims": bad, "verified": True})
    scored = score(case, result.model_copy(update={"answer": answer}))
    assert not scored["correct"]
    assert scored["checks"]["citations"] == [True, True, True, False]
    assert scored["checks"]["supported"] == 3


@pytest.fixture
def equipment():
    doc = DOC.model_copy(update={"domain": "equipment", "applicable_object": "", "title": "测量仪"})
    manual = Parsed(document=doc, blocks=(Block(block_id="b", original_text=SENTENCE),))
    question = "Z70的净重和额定功率是多少？"
    result = Workbench((manual,), today=TODAY).ask(Query(domain="equipment", question=question))
    assert result.answer.answer == f"{SENTENCE} [c1]"
    case = dict(
        CASE,
        question=question,
        tags=[],
        task_type="single",
        applicable_object="",
        gold_answer_points=["4kg", "7W"],
        required_evidence_groups=[group(SENTENCE)],
    )
    return case, result


def test_two_facts_can_share_one_rendered_line_without_losing_a_binding(equipment):
    case, result = equipment
    scored = score(case, result)
    assert scored["correct"]
    assert scored["checks"]["supported"] == scored["checks"]["bindings"] == 2


def test_direct_context_must_match_the_index(equipment):
    case, result = equipment
    source = result.retrieval.context[0].chunk
    stale = source.model_copy(update={"text": SENTENCE.replace("7W", "9W")})
    assert not score(case, result, chunks={source.chunk_id: stale})["correct"]


@pytest.mark.parametrize(
    "change",
    [
        {"chunk_id": "hidden"},
        {"original_quote": "额定功率为8W。"},
        {"attribute": "重量"},
        {"value": "8"},
        {"unit": "kW"},
        {"value": "4", "unit": "kg"},
        {"object": "Z71"},
        {"attribute": "率"},
        {"citation_id": "c2"},
    ],
)
def test_shared_line_still_requires_support_for_each_claim(equipment, change):
    case, result = equipment
    first, second = result.answer.claims
    answer = result.answer.model_copy(update={"claims": (first, second.model_copy(update=change))})
    row = score(case, result.model_copy(update={"answer": answer}))
    assert not row["correct"]
    assert row["checks"]["supported"] == 1


def test_a_duplicate_claim_cannot_inflate_support(equipment):
    case, result = equipment
    first, _ = result.answer.claims
    answer = result.answer.model_copy(update={"claims": (first, first)})
    scored = score(case, result.model_copy(update={"answer": answer}))
    assert not scored["correct"]
    assert scored["checks"]["supported"] == 1


def test_duplicate_returned_citations_do_not_match_one_rendered_line(equipment):
    case, result = equipment
    answer = result.answer.model_copy(update={"citations": ("c1", "c1")})
    row = score(case, result.model_copy(update={"answer": answer}))
    assert not row["checks"]["attributed"]


@pytest.mark.parametrize(
    "rendered",
    [
        f"{SENTENCE}[c1][c1]",
        f"{SENTENCE}[c1]{SENTENCE}[c1]",
        f"{SENTENCE}[c1]另有补贴。",
    ],
)
def test_deduplication_applies_only_to_the_expected_display(equipment, rendered):
    case, result = equipment
    answer = result.answer.model_copy(update={"answer": rendered})
    row = score(case, result.model_copy(update={"answer": answer}))
    assert not row["correct"]
    assert not row["checks"]["attributed"]
