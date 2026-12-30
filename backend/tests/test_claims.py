from datetime import date

import pytest
from rag_app.core.answer import generate, verify_answer
from rag_app.core.models import (
    Answer,
    Chunk,
    Document,
    Evidence,
    Locator,
    Options,
    Plan,
    Query,
)

TODAY = date(2026, 10, 1)
DOC = Document(
    document_id="permit-2", document_family_id="permit", document_number="试办〔2025〕30号",
    document_version="2", title="示例室内绿化登记", source_hash="a" * 64,
    effective_from=date(2025, 7, 1), applicable_object="家庭", region="示例区", service_item="绿化登记",
)
QUESTION = "首次申请绿化登记的办理时限和申请材料是什么？"
PLAN = Plan(
    query=Query(question=QUESTION, service_item=DOC.service_item, applicable_object=DOC.applicable_object,
                region=DOC.region),
    normalized=QUESTION, variants=(QUESTION,), entities={"row": ("首次申请",)},
    required=("办理时限", "申请材料"),
)
NOTE = "注：2026年1月1日前线上申请除外。"


def row(name, key, page, days, material, doc=DOC):
    headers = ("事项", "办理时限（工作日）", "申请材料")
    cells = (name, days, material)
    text = "\n".join((" | ".join(headers), " | ".join(cells), NOTE))
    return Chunk(
        chunk_id=key, block_id=key, parent_id="grid", text=text, document=doc,
        original_text=" | ".join(cells), headers=headers, cells=cells,
        footnotes=(NOTE,), units=("", "工作日", ""),
        locator=Locator(page_number=page, row=page, page_range=(1, 2), table_id="t", row_id=key),
    )


OTHER = row("续期", "other", 1, "3", "原件")
TARGET = row("首次申请", "target", 2, "6", "绿化图")
CONTEXT = (Evidence(citation_id="c1", chunk=OTHER, members=(OTHER, TARGET), text=OTHER.text + "\n" + TARGET.text),)


def answer(plan=PLAN, context=CONTEXT, allowed=(DOC,)):
    return generate(plan, context, allowed, Options(), today=TODAY)


def check(draft, **kwargs):
    return verify_answer(draft, PLAN, CONTEXT, (DOC,), today=TODAY, **kwargs)


def replace_claim(result, **updates):
    changed = result.claims[0].model_copy(update=updates)
    claims = changed, *result.claims[1:]
    return result.model_copy(update={
        "answer": "\n".join(f"{c.text} [{c.citation_id}]" for c in claims), "claims": claims,
    })


def test_parent_quote_has_origin_locator_and_numeric_unit():
    result = answer()
    assert result.status == "answered" and result.verified
    assert result.citations == ("c1",)
    assert {c.chunk_id for c in result.claims} == {"target"}
    assert all(c.locator == TARGET.locator and c.parent_id == "grid" for c in result.claims)
    assert "续期" not in result.answer and "绿化图" in result.answer and NOTE in result.answer
    duration = next(c for c in result.claims if c.attribute == "办理时限")
    assert (duration.value, duration.unit, duration.object) == ("6", "工作日", "首次申请")
    assert "办理时限（工作日）" in duration.original_quote
    assert "首次申请 | 6 | 绿化图" in duration.original_quote
    assert check(result).verified


@pytest.mark.parametrize("updates", [
    {"citation_id": "c9"}, {"document_id": "other"}, {"document_number": "异地办〔2025〕30号"},
    {"document_version": "1"}, {"chunk_id": "other"}, {"parent_id": "other"},
    {"original_quote": "6"}, {"original_quote": OTHER.text}, {"locator": OTHER.locator},
    {"object": "续期"}, {"attribute": "申请材料"}, {"value": "6.0"}, {"unit": "自然日"},
    {"effective_date": date(2026, 1, 1)}, {"support": "calculation"},
    {"text": "办理时限是60个工作日。"}, {"text": "无需申请，直接获批。"},
])
def test_reject_forged_claim_even_when_inline_text_agrees(updates):
    rejected = check(replace_claim(answer(), **updates))
    assert rejected.status == "refused"
    assert not rejected.claims and not rejected.citations and not rejected.verified


def test_reject_extra_lines_swapped_markers_omitted_footnotes_and_wrong_citations():
    original = answer()
    shortened = original.model_copy(update={
        "answer": "\n".join(original.answer.splitlines()[:-1]), "claims": original.claims[:-1],
    })
    for result in (
        shortened,
        original.model_copy(update={"answer": original.answer + "\n免缴费用 [c1]"}),
        original.model_copy(update={"answer": original.answer.replace("[c1]", "[c2]")}),
        original.model_copy(update={"citations": ("c1", "c2")}),
        original.model_copy(update={"citations": ()}),
        original.model_copy(update={"claims": ()}),
    ):
        assert check(result).status == "refused"


@pytest.mark.parametrize("field,value", [
    ("page_number", 1), ("slide_number", 1), ("document_ids", ("x",)), ("region", "外区"),
    ("applicable_object", "企业"), ("service_item", "签证"),
])
def test_wrong_filter_never_uses_sibling_or_similar_scope(field, value):
    plan = PLAN.model_copy(update={"query": PLAN.query.model_copy(update={field: value})})
    assert answer(plan).reason_code == "UNCOVERED"
    assert verify_answer(answer(), plan, CONTEXT, (DOC,), today=TODAY).status == "refused"


def test_authorized_exact_version_and_parent_membership_required():
    other_doc = DOC.model_copy(update={"source_hash": "b" * 64})
    for member in (
        TARGET.model_copy(update={"document": other_doc}),
        TARGET.model_copy(update={"parent_id": "private"}),
        TARGET.model_copy(update={"text": TARGET.text + "额外内容"}),
    ):
        context = (CONTEXT[0].model_copy(update={"members": (OTHER, member)}),)
        assert answer(context=context).status == "refused"
    assert answer(allowed=()).status == "refused"
    assert answer(allowed=(other_doc,)).status == "refused"
    assert answer(context=CONTEXT + CONTEXT).status == "refused"
    assert answer(PLAN.model_copy(update={"sources": ("different",)})).status == "refused"


def test_reject_forged_or_unbound_table_metadata():
    for change in (
        {"cells": ("首次申请", "3", "绿化图")},
        {"headers": ("事项", "材料", "办理时限（工作日）")},
        {"units": ("", "小时", "")},
        {"footnotes": ("申请渠道不限。",)},
    ):
        chunk = TARGET.model_copy(update=change)
        context = (Evidence(chunk=chunk, text=chunk.text, citation_id="c1"),)
        assert answer(context=context).status == "refused"


def test_independent_semantic_plugin_can_only_veto_and_cannot_leak_errors():
    result = answer()
    assert check(result, verifier=lambda claim, member, plan: member == TARGET).verified
    assert check(result, verifier=lambda claim, member, plan: claim.unit != "工作日").status == "refused"
    assert check(replace_claim(result, unit="天"), verifier=lambda *_: True).status == "refused"

    def unavailable(*_):
        raise RuntimeError("private")

    failed = check(result, verifier=unavailable)
    assert failed.status == "system_error" and "private" not in failed.answer


def test_failed_provider_cannot_leak_uncited_text_via_a_refusal():
    provider = Answer(status="refused", reason_code="UNCOVERED", answer="办理时限90天。")
    assert "90" not in check(provider).answer


def test_separate_parent_note_requires_exact_date_channel_and_own_location():
    note_text = "2026年3月1日起仅限线上渠道。"
    child = TARGET.model_copy(update={"text": TARGET.text.replace("\n" + NOTE, ""), "footnotes": (note_text,)})
    note = Chunk(
        chunk_id="note", block_id="note", parent_id="grid", document=DOC, text=note_text,
        locator=Locator(page_number=3, table_id="t"),
    )
    combined = Evidence(citation_id="c2", chunk=child, text=child.text + "\n" + note.text, members=(child, note))
    result = answer(context=(combined,))
    assert result.verified
    assert any(c.original_quote == note_text and c.locator == note.locator for c in result.claims)
    alone = Evidence(citation_id="c2", chunk=child, text=child.text)
    assert answer(context=(alone,)).status == "refused"
    changed = result.model_copy(update={"answer": result.answer.replace("线上渠道", "窗口渠道")})
    assert verify_answer(changed, PLAN, (combined,), (DOC,), today=TODAY).status == "refused"
