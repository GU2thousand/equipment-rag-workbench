import pytest
from rag_app.core.models import Evidence, Locator

from evaluation.civic_scoring import score
from evaluation.tests.test_civic_scoring import (
    CASE,
    ROW,
    RULE,
    TERM,
    answered,
    claim,
    run,
)


def row_grade(printed, subject, *, shown=None, requested=(), domain="civic"):
    text = ROW.text.replace("首次申请", printed)
    row = ROW.model_copy(
        update={
            "document": ROW.document.model_copy(update={"domain": domain}),
            "cells": (printed, *ROW.cells[1:]),
            "text": text,
            "original_text": text.splitlines()[1],
        }
    )
    term = TERM.model_copy(
        update={
            "original_quote": text,
            "object": subject,
            "text": TERM.text.replace("首次申请", shown or printed),
        }
    )
    result = run(answered(term), chunks=(row,))
    plan = result.plan.model_copy(
        update={
            "query": result.plan.query.model_copy(update={"domain": domain}),
            "entities": {"row": requested},
        }
    )
    case = dict(
        CASE,
        gold_answer_points=["5工作日"],
        required_evidence_groups=[
            {"any_of": [{"document_id": row.document.document_id, "quote": row.original_text}]}
        ],
    )
    return score(case, result.model_copy(update={"plan": plan}), chunks={row.chunk_id: row})


@pytest.mark.parametrize(
    ("printed", "subject"),
    [
        ("首次申请", "首次申请"),
        ("首办", "首次申请"),
        ("初次申请", "首次申请"),
        ("第一次申请", "首次申请"),
        ("变更信息", "信息变更"),
        ("办理续期", "续期"),
    ],
)
def test_civic_claim_keeps_the_printed_subject_and_canonical_key(printed, subject):
    row = row_grade(printed, subject, requested=(subject,))
    assert row["correct"]
    assert row["metrics"]["citation_support"]["value"] == row["metrics"]["fact_recall"]["value"] == 1


@pytest.mark.parametrize(
    ("subject", "changes"),
    [
        ("信息变更", {}),
        ("首办", {}),
        ("首次申请", {"shown": "初次申请"}),
        ("首次申请", {"shown": "首次申请"}),
        ("首次申请", {"requested": ("信息变更",)}),
        ("首次申请", {"domain": "equipment"}),
    ],
)
def test_aliases_do_not_authorize_another_subject_or_rewritten_display(subject, changes):
    checks = row_grade("首办", subject, **changes)["checks"]
    assert checks["context"] == [True]
    assert checks["supported"] == 0 and checks["bindings"] == 1
    assert checks["facts"] == checks["citations"] == [False]


def location_grade(field, projection, *, page=None, exception=None, note_position=2):
    def at(number):
        return Locator(table_id="t", **{field: number})

    note = RULE.model_copy(
        update={"locator": at(note_position), "text": "注：" + RULE.text, "original_text": "注：" + RULE.text}
    )
    header, original = ROW.text.splitlines()
    row = ROW.model_copy(
        update={
            "locator": at(1),
            "text": ROW.text + "\n" + note.text,
            "original_text": original,
            "footnotes": (note.text,),
        }
    )
    label = ROW.model_copy(
        update={
            "chunk_id": "header",
            "block_id": "header",
            "cells": (),
            "text": header,
            "original_text": header,
            "locator": at(1),
        }
    )
    members = (row, label, note)
    if projection == "direct":
        context = None
    else:
        if projection == "inline":
            members = (row, note)
        text = "\n".join(c.text for c in members) if projection == "expanded" else row.text
        context = (Evidence(chunk=row, members=members, text=text, citation_id="c1"),)
    term = TERM.model_copy(update={"locator": row.locator})
    exception_claim = claim(note, "c3" if context is None else "c1", attribute="例外")
    result = run(answered(term, exception_claim), chunks=members, context=context)
    plan = result.plan.model_copy(
        update={
            "query": result.plan.query.model_copy(update={field: page}),
            "required": ("办理时限", "例外"),
            "entities": {"exception_" + field: (str(exception),)} if exception else {},
        }
    )
    case = dict(
        CASE,
        required_evidence_groups=[
            {"any_of": [{"document_id": row.document.document_id, "quote": quote, field: position}]}
            for quote, position in ((original, 1), (note.text, note_position))
        ],
    )
    return score(case, result.model_copy(update={"plan": plan}), chunks={c.chunk_id: c for c in members})


@pytest.mark.parametrize(
    ("field", "projection"),
    [("page_number", kind) for kind in ("direct", "expanded", "inline", "compact")]
    + [("slide_number", kind) for kind in ("direct", "expanded", "inline")],
)
@pytest.mark.parametrize(
    ("scope", "supported"),
    [
        ({}, [True, True]),
        ({"exception": 2}, [True, True]),
        ({"exception": 1}, [True, False]),
        ({"page": 1}, [True, False]),
        ({"page": 2}, [False, True]),
        ({"page": 3}, [False, False]),
    ],
)
def test_each_projection_keeps_only_allowed_physical_members(field, projection, scope, supported):
    scored = location_grade(field, projection, **scope)
    assert scored["correct"] is all(supported)
    for check in ("context", "citations", "facts"):
        assert scored["checks"][check] == supported
    for name in ("context_recall", "citation_completeness", "citation_support", "fact_recall"):
        metric = scored["metrics"][name]
        assert (metric["numerator"], metric["denominator"]) == (sum(supported), 2)


@pytest.mark.parametrize(
    ("scope", "supported"),
    [({"page": 1}, [True, True]), ({"page": 2}, [False, False]), ({"exception": 2}, [True, False])],
)
def test_compact_slide_preserves_the_physical_note_location(scope, supported):
    graded = location_grade("slide_number", "compact", note_position=1, **scope)
    assert graded["checks"]["citations"] == supported
    assert graded["checks"]["supported"] == sum(supported)
    assert graded["checks"]["bindings"] == 2


@pytest.mark.parametrize(
    "scope", [{}, {"exception": 2}, {"exception": 1}, {"page": 1}, {"page": 2}, {"page": 3}]
)
def test_compact_table_cannot_join_a_row_and_note_across_slides(scope):
    graded = location_grade("slide_number", "compact", **scope)
    assert not graded["correct"]
    assert graded["checks"]["context"] == graded["checks"]["citations"] == [False, False]
    assert graded["checks"]["supported"] == 0 and graded["checks"]["bindings"] == 2


def continued_grade(
    cell,
    *,
    printed="型号 | 额定电压 | 重量",
    repeated="",
    source=False,
    page=None,
    fake_header=False,
    wanted=None,
    row_changes=None,
):
    doc = ROW.document.model_copy(update={"domain": "equipment"})
    at = Locator(table_id="voltage", page_range=(1, 2), page_number=1)
    labels = ("型号", "额定电压（V）", "重量（kg）")
    values = ("X420", cell, "8")
    heading, original = " | ".join(labels), " | ".join(values)
    header = ROW.model_copy(
        update={
            "document": doc,
            "locator": at,
            "chunk_id": "head",
            "block_id": "h",
            "cells": (),
            "text": heading,
            "original_text": heading,
            "headers": labels,
            "units": ("", "V", "kg"),
        }
    )
    row = header.model_copy(
        update={
            "locator": at.model_copy(update={"page_number": 2}),
            "chunk_id": "row",
            "block_id": "r",
            "text": heading + "\n" + original,
            "original_text": original,
            "cells": values,
            "char_range": (0, len(original)),
            "printed_header": printed,
            "repeated_units": ("", repeated, ""),
        }
    )
    if row_changes:
        row = row.model_copy(update=row_changes)
    term = claim(
        row,
        support="table",
        object="X420",
        attribute="额定电压",
        value="220",
        unit="V",
        original_quote=row.text if fake_header else original,
        text="X420的额定电压为220V。",
    )
    unit = claim(
        header,
        "c2",
        object="额定电压",
        attribute="表头单位",
        value=labels[1],
        unit="V",
        text="表头为“额定电压（V）”。",
    )
    result = run(
        answered(term, unit) if source else answered(term), chunks=(row, header) if source else (row,)
    )
    query = result.plan.query.model_copy(update={"domain": "equipment", "page_number": page})
    case = dict(
        CASE,
        gold_answer_points=["220V"],
        required_evidence_groups=[
            {"any_of": [{"document_id": doc.document_id, "quote": wanted or original, "page_number": 2}]}
        ],
    )
    return score(case, result.model_copy(update={"plan": result.plan.model_copy(update={"query": query})}))


@pytest.mark.parametrize(
    ("cell", "options", "supported", "total"),
    [
        ("220V", {"page": 2}, 1, 1),
        ("220V", {"page": 2, "printed": ""}, 1, 1),
        ("220", {"page": 2, "printed": "型号 | 额定电压（V） | 重量", "repeated": "V"}, 1, 1),
        ("220", {"source": True}, 2, 2),
        ("220", {"source": True, "page": 2}, 0, 2),
        ("220", {"page": 2}, 0, 1),
        ("220", {"page": 2, "repeated": "V"}, 0, 1),
        ("220", {"page": 2, "printed": "型号 | 额定电压 | 重量（V）", "repeated": "V"}, 0, 1),
        ("220V", {"page": 2, "fake_header": True}, 0, 1),
        ("220V", {"page": 2, "printed": None, "fake_header": True}, 0, 1),
        ("220", {"source": True, "fake_header": True}, 0, 2),
        ("220V", {"page": 2, "row_changes": {"char_range": (1, 15)}}, 0, 1),
        ("220V", {"page": 2, "row_changes": {"text": "型号 | 非电压 | 重量\nX420 | 220V | 8"}}, 0, 1),
    ],
)
def test_continued_row_only_cites_the_unit_where_it_is_printed(cell, options, supported, total):
    graded = continued_grade(cell, **options)
    assert graded["correct"] is (supported == total)
    support = graded["metrics"]["citation_support"]
    assert (support["numerator"], support["denominator"]) == (supported, total)


def test_a_shared_header_does_not_become_a_physical_quote_on_the_next_page():
    checks = continued_grade("220", source=True, wanted="额定电压（V）")["checks"]
    assert checks["supported"] == 2
    assert checks["context"] == checks["citations"] == [False]

@pytest.mark.parametrize(
    ("variant", "valid"),
    [
        ("printed", True), ("path", False), ("missing", False), ("different", False),
        ("row_only", False), ("duplicates", False), ("no_table", False),
    ],
)
def test_physical_worksheet_heading_and_row_must_agree(variant, valid):
    leaf, raw = ROW.text.splitlines()
    labels = tuple("线上 / " + part for part in ROW.headers)
    if variant == "duplicates":
        labels = (*labels[:-1], "线下 / 受理条件")
    printed = {
        "path": " | ".join(labels),
        "missing": "",
        "different": leaf.replace("受理条件", "受理地区"),
        "duplicates": leaf.replace("材料", "受理条件"),
    }.get(variant, leaf)
    location = Locator(sheet_name="流程", row=4, cell_range="A4:D4", table_id=None if variant == "no_table" else "a")
    text = f"{printed}\n{raw}" if variant != "row_only" else " | ".join(labels) + "\n" + raw
    row = ROW.model_copy(update={
        "locator": location, "printed_header": "" if variant == "row_only" else printed,
        "text": text, "original_text": raw, "char_range": (0, len(raw)), "headers": labels,
    })
    term = TERM.model_copy(update={"locator": location, "original_quote": raw if variant == "row_only" else text})
    case = dict(CASE, gold_answer_points=["5工作日"], required_evidence_groups=[
        {"any_of": [{"document_id": row.document.document_id, "sheet_name": "流程", "row": 4, "quote": raw}]}
    ])
    graded = score(case, run(answered(term), chunks=(row,)), chunks={row.chunk_id: row})
    assert graded["correct"] is valid
    assert graded["checks"]["supported"] == int(valid)
