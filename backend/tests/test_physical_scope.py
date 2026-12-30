from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.answer import generate, verify_answer
from rag_app.core.models import (
    Block,
    Document,
    Locator,
    Options,
    Parsed,
    Principal,
    Query,
)
from rag_app.core.pipeline import Workbench
from rag_app.core.tables import Layout

PAST = date(2025, 12, 31)
NOW = date(2026, 1, 1)
NOTE = "注：雨天禁止通电。"
HEADER = ("型号", "额定电压（V）")
SHORT = ("型号", "额定电压")


def policy(key, start, days, **scope):
    text = f"受理后{days}个工作日办结。"
    doc = Document(
        document_id=key, document_family_id=key, document_version="1", document_number=key,
        title="街边花架修缮指南", service_item="街边花架修缮", effective_from=start,
        source_hash=sha256(text.encode()).hexdigest(), **scope,
    )
    return Parsed(document=doc, blocks=(Block(block_id="days", original_text=text),))


@pytest.mark.parametrize(("region", "applicant"), [("市级", "个人"), ("青岭区", "不限")])
def test_each_claim_uses_the_preferred_visible_policy_on_its_own_day(region, applicant):
    fallback = policy("broad", PAST, 8, region=region, applicable_object=applicant)
    local = policy("local", NOW, 3, region="青岭区", applicable_object="个人",
                   visibility="restricted", roles=("staff",))
    bench = Workbench((fallback, local), today=NOW)
    query = Query(question="青岭区个人街边花架修缮的办理时限是多少？", compare_dates=(PAST, NOW))
    public = bench.ask(query)
    assert public.answer.verified
    assert [(c.document_id, c.effective_date) for c in public.answer.claims] == [("broad", PAST), ("broad", NOW)]
    staff = Principal(user_id="lin", roles=("staff",), regions=("青岭区",))
    result = bench.ask(query, staff)
    assert result.answer.verified
    assert [(c.document_id, c.effective_date) for c in result.answer.claims] == [("broad", PAST), ("local", NOW)]
    assert not verify_answer(result.answer, result.plan, result.retrieval.context,
                             (fallback.document,), today=NOW).verified


def manual(*, repeat=SHORT, voltage="24", note=True):
    layout = Layout()
    layout.table([HEADER, ("T73", "12")], Locator(page_number=1),
                 title="表3 参数", positions=(0.1, 0.5))
    rows = [("T73-Pro", voltage)]
    if repeat:
        rows.insert(0, repeat)
    layout.table(rows, Locator(page_number=2), title="表3 参数（续）", positions=(0.1, 0.5))
    if note:
        layout.text(NOTE, Locator(page_number=2))
    blocks = layout.finish()
    doc = Document(
        document_id="sheet", document_family_id="sheet", document_version="1", document_number="T-3",
        title="仪器手册", domain="equipment",
        source_hash=sha256("\n".join(b.original_text for b in blocks).encode()).hexdigest(),
    )
    return Parsed(document=doc, blocks=blocks)


def voltage(source, model="T73-Pro", page=None):
    bench = Workbench((source,), options=Options(mode="bm25"), today=NOW)
    return bench.ask(Query(question=f"{model}的额定电压是多少？", domain="equipment", page_number=page))


def test_pinned_page_cannot_claim_an_exception_printed_only_on_the_next_page():
    source = manual()
    regular = voltage(source, "T73")
    assert regular.answer.verified
    assert [(c.original_quote, c.locator.page_number) for c in regular.answer.claims if c.attribute == "例外"] == [
        (NOTE, 2),
    ]
    pinned = voltage(source, "T73", 1)
    assert pinned.answer.status == "refused" and not pinned.answer.claims
    assert not verify_answer(regular.answer, pinned.plan, pinned.retrieval.context,
                             (source.document,), today=NOW).verified


@pytest.mark.parametrize("repeat", [SHORT, None])
def test_pinned_continuation_needs_a_printed_unit(repeat):
    source = manual(repeat=repeat, note=False)
    regular = voltage(source)
    assert regular.answer.verified
    assert {(c.attribute, c.locator.page_number, c.unit) for c in regular.answer.claims} == {
        ("额定电压", 2, "V"), ("表头单位", 1, "V"),
    }
    pinned = voltage(source, page=2)
    assert pinned.answer.status == "refused" and not pinned.answer.claims


@pytest.mark.parametrize(("repeat", "cell"), [(HEADER, "24"), (SHORT, "24V")])
def test_pinned_continuation_accepts_a_unit_in_its_own_header_or_cell_and_its_own_note(repeat, cell):
    result = voltage(manual(repeat=repeat, voltage=cell), page=2)
    assert result.answer.verified
    assert all(c.locator.page_number == 2 for c in result.answer.claims)
    assert {(c.attribute, c.value, c.unit) for c in result.answer.claims} == {
        ("额定电压", "24", "V"), ("例外", NOTE, ""),
    }


@pytest.mark.parametrize(("model", "note", "repeat", "verified"), [
    ("T73", True, SHORT, False),
    ("T73-Pro", False, SHORT, False),
    ("T73-Pro", False, HEADER, True),
    ("T73", False, SHORT, True),
])
def test_retrieving_just_a_row_never_transfers_authorship_of_another_page(model, note, repeat, verified):
    source = manual(note=note, repeat=repeat)
    result = voltage(source, model)
    assert result.answer.verified
    item = next(e for e in result.retrieval.context if e.chunk.cells and e.chunk.cells[0] == model)
    isolated = item.model_copy(update={"members": (), "text": item.chunk.text})
    answer = generate(result.plan, (isolated,), (source.document,), Options(), today=NOW)
    assert answer.verified is verified
    if not verified:
        assert answer.reason_code == "UNCOVERED" and not answer.claims


def compact_result(note=True):
    text = "型号 | 额定电压（V）\nT73 | 12\nT73-Pro | 24" + ("\n" + NOTE if note else "")
    bench = Workbench((manual(note=note),), options=Options(mode="bm25", max_chars=len(text)), today=NOW)
    result = bench.ask(Query(question="T73和T73-Pro的额定电压分别是多少？", domain="equipment"))
    item, = result.retrieval.context
    assert item.text == text
    return result, item


def test_compact_projection_binds_both_original_rows_the_header_and_the_note():
    result, item = compact_result()
    assert result.answer.verified
    assert {(c.object, c.value, c.unit, c.locator.page_number) for c in result.answer.claims
            if c.support == "table"} == {("T73", "12", "V", 1), ("T73-Pro", "24", "V", 2)}
    assert {(c.original_quote, c.locator.page_number) for c in result.answer.claims
            if c.support != "table"} == {(" | ".join(HEADER), 1), (NOTE, 2)}
    assert {c.chunk_id for c in result.answer.claims} == {m.chunk_id for m in item.members}


def test_compact_projection_rejects_substitutions_even_if_one_requested_row_remains_visible():
    result, item = compact_result(note=False)
    first, second, header = item.members
    only_first = result.plan.model_copy(update={"models": ("T73",)})
    allowed = (first.document,)
    alternate = first.document.model_copy(update={"source_hash": "0" * 64})
    assert generate(only_first, (item,), allowed, Options(), today=NOW).verified
    for change in (
        {"text": item.text + "\n其他材料"},
        {"text": item.text.replace("24", "99")},
        {"text": first.text},
        {"chunk": first.model_copy(update={"chunk_id": "other"})},
        {"members": (first, second.model_copy(update={"document": alternate}), header)},
        {"members": (first, second.model_copy(update={"parent_id": "other"}), header)},
        {"members": (first, second.model_copy(update={"chunk_id": first.chunk_id}), header)},
        {"members": (first, second.model_copy(update={"block_id": first.block_id}), header)},
        {"members": (first, second.model_copy(update={"original_text": "T73-Pro | 99"}), header)},
    ):
        altered = item.model_copy(update=change)
        answer = generate(only_first, (altered,), allowed, Options(), today=NOW)
        assert answer.status == "refused" and not answer.claims
    pinned = only_first.model_copy(update={"query": only_first.query.model_copy(update={"page_number": 1})})
    assert generate(pinned, (item,), allowed, Options(), today=NOW).status == "refused"
