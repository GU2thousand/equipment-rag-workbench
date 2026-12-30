from datetime import date

import pytest
from rag_app.core.models import Chunk, Document, Hit, Locator, Options, Plan, Query
from rag_app.core.selection import select_context


def plan(**values):
    query = Query(question="检索", domain="equipment")
    return Plan(query=query, normalized=query.question, variants=(query.question,), **values)


def hit(ident, text, doc="guide", **values):
    document = Document(
        domain="equipment", document_id=doc, document_family_id=doc,
        source_hash="b" * 64, title="设备手册", document_number=doc, document_version="1",
    )
    chunk = Chunk(chunk_id=ident, document=document, block_id=ident, text=text, **values)
    return Hit(chunk=chunk, score=1)


def ids(context):
    return [item.chunk.chunk_id for item in context]


@pytest.mark.parametrize("k", [5, 6, 7])
def test_original_fixed_sizes_and_dynamic_limit(k):
    hits = tuple(hit(str(i), f"工序{i}") for i in range(9))
    context, excluded = select_context(hits, plan(), Options(selection="fixed", final_k=k))
    assert ids(context) == list(map(str, range(k)))
    assert [item["reason"] for item in excluded] == ["final_k"] * (9 - k)
    dynamic, _ = select_context(hits, plan(), Options(selection="dynamic", final_k=k))
    assert len(dynamic) == min(6, k)


def test_target_workbook_below_fixed_cutoff_keeps_units_and_distinguishes_model_suffixes():
    distractors = tuple(hit(str(i), f"维护记录{i}") for i in range(4))
    wrong = hit("pro", "型号 | 电压(V) | 量程(kPa)\nK310-Pro | 48 | 40", "spec")
    right = hit("row", "型号 | 电压(V) | 量程(kPa)\nK310 | 24 | 55", "spec")
    hits = (*distractors, wrong, right)
    request = plan(sources=("spec",), models=("K310",), required=("额定电压", "量程"))
    old, excluded = select_context(hits, request, Options(selection="fixed", final_k=5))
    assert "row" not in ids(old) and {"reason": "final_k", "chunk_id": "row"} in excluded
    context, excluded = select_context(hits, request, Options(final_k=5))
    assert context[0].text == right.chunk.text and "pro" not in ids(context)
    assert {"reason": "model_mismatch", "chunk_id": "pro"} in excluded


def test_two_reserved_source_hits_then_global_top_up_and_required_evidence():
    hits = (
        hit("a", "巡检记录"), hit("b", "清洁记录"),
        hit("step1", "操作步骤一", "manual"), hit("step2", "操作步骤二", "manual"),
        hit("safe", "安全要求", "manual"), hit("limit", "压力范围", "table"),
    )
    request = plan(sources=("manual",), required=("操作步骤", "安全", "工作压力"))
    first, _ = select_context(hits, request, Options(selection="priority", final_k=3))
    assert ids(first) == ["step1", "step2", "a"]
    covered, _ = select_context(hits, request, Options(final_k=3))
    assert ids(covered) == ["step1", "safe", "limit"]


def test_dedup_and_budget_keep_whole_content_and_regenerate_ids():
    hits = (
        hit("a", "阈值=1。"), hit("a", "阈值=1。"), hit("same", "阈值=1。"),
        hit("similar", "阈值 = 1"), hit("long", "不应截断此段文字或遗漏条件"),
        hit("b", "阈值=2。"), hit("c", "阈值=1。", "other"),
    )
    context, excluded = select_context(hits, plan(), Options(max_chars=15))
    assert [(item.citation_id, item.chunk.chunk_id) for item in context] == [
        ("c1", "a"), ("c2", "b"), ("c3", "c")
    ]
    assert {item["reason"] for item in excluded} == {
        "duplicate_chunk", "duplicate_text", "near_duplicate", "char_budget"
    }


def test_rebuild_only_permitted_parent_siblings_and_never_leak_another_version_or_page():
    first = hit("first", "注意事项", parent_id="p", locator=Locator(page_number=2))
    last = hit("last", "操作步骤", parent_id="p", parent_text="敏感信息", locator=Locator(page_number=2))
    other = hit("other", "其他页", parent_id="p", locator=Locator(page_number=3))
    foreign = hit("foreign", "其他文件", "foreign", parent_id="p", locator=Locator(page_number=2))
    request = plan()
    request = request.model_copy(update={"query": request.query.model_copy(update={"page_number": 2})})
    chunks = (first.chunk, last.chunk, other.chunk, foreign.chunk)
    context, excluded = select_context((last, first), request, Options(), chunks=chunks)
    assert len(context) == 1 and context[0].text == "注意事项\n操作步骤"
    assert [c.chunk_id for c in context[0].members] == ["first", "last"]
    assert excluded == [{"reason": "duplicate_parent", "chunk_id": "first"}]
    child, _ = select_context((last,), request, Options(max_chars=4), chunks=chunks)
    assert child[0].text == "操作步骤" and child[0].members == ()


def test_low_scoring_candidates_cannot_steal_a_slot_even_with_exact_source():
    low = hit("low", "维护记录", "manual").model_copy(update={"rerank_score": 0.01})
    high = hit("high", "维护周期").model_copy(update={"rerank_score": 0.7})
    context, excluded = select_context(
        (low, high), plan(sources=("manual",)), Options(rerank=True, threshold=.7),
    )
    assert ids(context) == ["high"]
    assert excluded == [{"chunk_id": "low", "reason": "below_threshold"}]


def test_parent_enrichment_never_pushes_out_a_separate_required_evidence_group():
    first = hit("power", "功率3W", parent_id="p")
    extra = hit("history", "修订记录", parent_id="p")
    other = hit("range", "量程9m", "table")
    context, _ = select_context(
        (first, other), plan(required=("额定功率", "量程")), Options(max_chars=9),
        chunks=(first.chunk, extra.chunk, other.chunk),
    )
    assert ids(context) == ["power", "range"]
    assert context[0].members == ()


def test_selected_row_wins_even_if_the_same_headers_appear_above_it():
    first = hit("old", "项目 | 办理时限\n首次申请 | 3")
    change = hit("change", "项目 | 办理时限\n信息变更 | 5")
    query = Query(question="信息变更时限")
    request = Plan(
        query=query, normalized=query.question, variants=(query.question,),
        required=("办理时限",), entities={"row": ("信息变更",)},
    )
    rows = tuple(
        h.model_copy(update={"chunk": h.chunk.model_copy(update={
            "document": h.chunk.document.model_copy(update={"domain": "civic"})
        })}) for h in (first, change)
    )
    context, _ = select_context(rows, request, Options(final_k=1))
    assert ids(context) == ["change"]


@pytest.mark.parametrize(("field", "targets"), [
    ("region", ("河东区", "河西区")),
    ("applicable_object", ("企业", "个人")),
    ("service_item", ("借阅证", "停车证")),
])
def test_coverage_protects_each_requested_scope_after_reranking(field, targets):
    query = Query(question=f"{'和'.join(targets)}的申请材料分别有哪些？")
    request = Plan(query=query, normalized=query.question, variants=(query.question,),
                   required=("申请材料",), entities={field: targets})

    def evidence(i, key, text, score):
        doc = Document(
            document_id=f"policy{i}", document_family_id=f"policy{i}", document_version="1",
            source_hash="d" * 64, title="指南", document_number=f"册{i}", **{field: targets[i]},
        )
        return Hit(chunk=Chunk(document=doc, chunk_id=key, block_id=key, text=text), score=1, rerank_score=score)

    ranked = (evidence(0, "r0", "申请材料为蓝表", .93), evidence(1, "r1", "申请材料为绿表", .22),
              evidence(0, "title", "指南", .1))
    options = Options(rerank=True, max_chars=sum(len(h.chunk.text) for h in ranked[:2]))
    context, _ = select_context(ranked, request, options)
    assert ids(context) == ["r0", "r1"]
    strict, excluded = select_context(ranked, request, options.model_copy(update={"threshold": .3}))
    assert ids(strict) == ["r0"]
    assert {"chunk_id": "r1", "reason": "below_threshold"} in excluded


def test_dynamic_cutoff_follows_the_score_gap_but_required_evidence_can_survive_it():
    hits = tuple(
        hit(str(i), text).model_copy(update={"rerank_score": score})
        for i, (text, score) in enumerate((
            ("操作步骤", .93), ("位置", .85), ("说明", .2), ("量程", .1), ("附录", .05),
        ))
    )
    request = plan(required=("操作步骤", "量程"))
    fixed, _ = select_context(hits, request, Options(selection="fixed", rerank=True))
    dynamic, excluded = select_context(hits, request, Options(selection="dynamic", rerank=True))
    coverage, _ = select_context(hits, request, Options(selection="coverage", rerank=True))
    assert len(fixed) == 5
    assert ids(dynamic) == ["0", "1"]
    assert {row["reason"] for row in excluded} == {"dynamic_k"}
    assert ids(coverage) == ["0", "3"]


def test_uniform_reranking_without_a_score_gap_keeps_all_qualified_hits():
    hits = tuple(
        hit(str(i), f"事项{i}").model_copy(update={"rerank_score": 1 - i / 10}) for i in range(8)
    )
    dynamic, _ = select_context(hits, plan(), Options(selection="dynamic", rerank=True))
    assert len(dynamic) == 6


def test_footnote_reference_does_not_rebind_a_model_column():
    headers = ("型号", "电压(V)")
    wrong = hit(
        "other", "型号 | 电压(V)\nK310-Pro | 48\n另见 K310 的配置说明。", "spec",
        headers=headers, cells=("K310-Pro", "48"), parent_id="table",
    )
    target = hit("base", "型号 | 电压(V)\nK310 | 24", "spec", headers=headers, cells=("K310", "24"), parent_id="table")
    request = plan(models=("K310",), sources=("spec",), required=("额定电压",))
    context, excluded = select_context((wrong, target), request, Options(), chunks=(wrong.chunk, target.chunk))
    assert ids(context) == ["base"] and context[0].text == target.chunk.text
    assert excluded == [{"chunk_id": "other", "reason": "model_mismatch"}]


def test_fixed_parent_always_contains_the_ranked_child_even_with_a_different_model():
    hits = tuple(
        hit(f"k{i}", f"型号 | 电压(V)\n{model} | {i}", headers=("型号", "电压(V)"),
            cells=(model, str(i)), parent_id="specs")
        for i, model in enumerate(("M9-Pro", "M9", "M9"), 1)
    )
    context, excluded = select_context(
        hits, plan(models=("M9",)), Options(selection="fixed"), chunks=tuple(h.chunk for h in hits),
    )
    assert all(e.chunk.text in e.text and (not e.members or e.chunk in e.members) for e in context)
    assert ids(context) == ["k1", "k2"]
    assert context[0].text == hits[0].chunk.text
    assert context[1].text == "\n".join(h.chunk.text for h in hits[1:])
    assert excluded == [{"chunk_id": "k3", "reason": "duplicate_parent"}]


def test_cross_page_table_header_and_original_note_stay_with_their_row_within_budget():
    headers = ("型号", "电压(V)", "兼容M9-Pro")
    first = Locator(table_id="spec", page_range=(1, 2), page_number=1)
    second = first.model_copy(update={"page_number": 2})
    heading = " | ".join(headers)
    note = "注：以铭牌为准。"
    header = hit("header", heading, parent_id="p", locator=first, headers=headers)
    target = hit("target", f"{heading}\nM9 | 12 | 否\n{note}", parent_id="p", locator=second,
                 headers=headers, cells=("M9", "12", "否"), footnotes=(note,))
    foot = hit("note", note, parent_id="p", locator=second)
    other = hit("other", "无关表格的注释", parent_id="p", locator=first.model_copy(update={"table_id": "other"}))
    extra = hit("extra", f"{heading}\nM9 | 24 | 是", parent_id="p", locator=first,
                headers=headers, cells=("M9", "24", "是"))
    chunks = tuple(h.chunk for h in (header, extra, target, foot, other))
    request = plan(models=("M9",), required=("额定电压",))
    expected = f"{heading}\n{target.chunk.text}\n{note}"
    options = Options(max_chars=len(expected))
    context, _ = select_context((target,), request, options, chunks=chunks)
    assert context[0].text == expected
    assert [c.chunk_id for c in context[0].members] == ["header", "target", "note"]
    pinned = request.model_copy(update={"query": request.query.model_copy(update={"page_number": 2})})
    filtered, _ = select_context((target,), pinned, Options(), chunks=chunks)
    assert [c.chunk_id for c in filtered[0].members] == ["target", "note"]


@pytest.mark.parametrize(("intent", "title", "rule"), [
    ("deadline", "青禾区图书借阅证受理指南", "受理后8个工作日内办结，受理当日不计入。"),
    ("subsidy", "青禾区图书借阅补贴指南", "补贴按核定支出的12%计算，封顶350元，按四舍五入保留两位小数。"),
])
def test_explicit_calculation_rule_survives_title_score_gap_when_required_is_empty(intent, title, rule):
    query = Query(question="请计算" + title)
    request = Plan(
        query=query, normalized=query.question, variants=(query.question,),
        intents=("calculation", intent),
    )
    doc = Document(
        document_id="leaflet", document_family_id="leaflet", title=title,
        source_hash="c" * 64, document_number="书阅01", document_version="1",
    )
    ranked = tuple(
        Hit(
            chunk=Chunk(chunk_id=key, block_id=key, document=doc, parent_id=key, text=text),
            score=0.01, rerank_score=score,
        )
        for key, text, score in (("title", title, .68), ("rule", rule, .21), ("other", "材料清单", .18))
    )
    context, _ = select_context(ranked, request, Options(rerank=True), chunks=tuple(h.chunk for h in ranked))
    assert context[0].text == rule


def test_compared_table_rows_are_not_replaced_by_prose_mentions():
    query = Query(question="两年续期时限分别是多久？", compare_dates=(date(2024, 8, 9), date(2025, 8, 9)))
    request = Plan(query=query, normalized=query.question, variants=(query.question,),
                   intents=("table", "compare"), required=("办理时限",), entities={"row": ("续期",)})

    def version(key, label, score, cells=()):
        sample = hit(key, label, cells=cells, headers=("项目", "办理时限") if cells else ())
        doc = sample.chunk.document.model_copy(update={"domain": "civic", "document_id": key[-1]})
        return sample.model_copy(update={"chunk": sample.chunk.model_copy(update={"document": doc}),
                                         "rerank_score": score})

    ranked = (
        version("text1", "续期办理时限以当年窗口公告为准", .91),
        version("row2", "项目 | 办理时限\n续期 | 4天", .85, ("续期", "4天")),
        version("row1", "项目 | 办理时限\n续期 | 6天", .21, ("续期", "6天")),
        version("other1", "项目 | 办理时限\n信息变更 | 1天", .20, ("信息变更", "1天")),
    )
    opts = Options(rerank=True, final_k=2)
    context, _ = select_context(ranked, request, opts)
    assert set(ids(context)) == {"row1", "row2"}
    limited, excluded = select_context(ranked, request, opts.model_copy(update={"threshold": .5}))
    assert "row1" not in ids(limited)
    assert {"chunk_id": "row1", "reason": "below_threshold"} in excluded
