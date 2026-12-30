from hashlib import sha256

import pytest
from rag_app.core.chunking import chunks
from rag_app.core.models import Document, Locator, Parsed
from rag_app.core.parsing import parse_document
from rag_app.core.tables import Layout


def parsed(text, ext="txt", **updates):
    data = text.encode()
    doc = Document(
        document_id="rain9", document_family_id="rain", document_number="R-9", document_version="v2",
        title="花坛管理细则", filename=f"doc.{ext}", source_hash=sha256(data).hexdigest(),
        region="水街", service_item="花坛维护", applicable_object="企业",
    ).model_copy(update=updates)
    return parse_document(doc, data)


def test_window_keeps_legacy_offsets_and_no_structural_inheritance():
    source = parsed("甲" * 517 + "乙" * 210)
    a, b = chunks(source, "window")
    assert a.char_range == (0, 600) and b.char_range == (500, 727)
    assert a.text[-100:] == b.text[:100] and b.text == source.blocks[0].original_text[500:]
    assert a.chunk_id != b.chunk_id
    assert not any([a.parent_id, a.parent_text, a.headers, a.footnotes])
    assert a.search_text == a.text
    assert a.chunk_id == chunks(source, "window")[0].chunk_id


def test_a_b_c_d_and_optional_variants_keep_generated_text_out_of_sources():
    source = parsed("材料,用量（吨）\n碎石,3024\n砂土,5222\n注：冬季另行核定。,\n", "csv")
    by_strategy = {strategy: chunks(source, strategy)
                   for strategy in ("window", "row", "parent", "title", "summary", "questions")}
    window = next(c for c in by_strategy["window"] if "碎石" in c.text)
    assert "用量" not in window.text and not window.cells
    variants = {k: next(c for c in cs if c.cells and c.cells[0] == "碎石")
                for k, cs in by_strategy.items() if k != "window"}
    row = variants["row"]
    assert row.headers == ("材料", "用量（吨）") and row.units == ("", "吨")
    assert not row.parent_id and "用量（吨）" in row.text
    assert row.original_text == "碎石 | 3024"
    parent = variants["parent"]
    assert parent.parent_id and "砂土 | 5222" in parent.parent_text
    assert parent.parent_text.count("用量（吨）") == 1
    assert parent.parent_text.count("注：冬季另行核定。") == 1
    assert parent.search_text == parent.text and "花坛管理细则" not in parent.text
    assert "砂土" not in parent.text and "砂土" not in parent.search_text
    assert all(c.parent_id == parent.parent_id for c in by_strategy["parent"])
    note, = [c for c in by_strategy["parent"] if not c.cells]
    assert note.original_text == "注：冬季另行核定。" and note.locator.row == 4
    assert all(word in variants["title"].search_text for word in ("花坛管理细则", "R-9", "水街", "花坛维护"))
    assert "？" in variants["questions"].search_text
    assert len({variants[k].search_text for k in ("parent", "title", "summary", "questions")}) == 4
    for c in variants.values():
        assert c.original_text == row.original_text and c.text == row.text
        assert c.search_text.count("3024") == 1 and "5222" not in c.search_text
        assert c.block_id == row.block_id and c.locator == row.locator


def test_long_paragraph_splits_at_sentence_boundaries_without_losing_offsets():
    text = "每次申请只能提交一份材料。" * 32
    source = parsed(text)
    result = chunks(source, "parent", parent_limit=81)
    assert len({c.parent_id for c in result}) > 1
    cursor = 0
    for child in result:
        start, stop = child.char_range
        assert child.original_text == text[start:stop]
        assert child.text.endswith("。")
        assert start == cursor and stop > cursor
        assert len(child.parent_text) <= 81
        cursor = stop
    assert cursor == len(text)


def test_section_and_clause_boundaries_control_parent_recovery():
    source = parsed("# 准入\n第一条 事先备案。\n补交证明。\n第二条 事先审查。\n提前两天报送。\n# 期限\n次年复审。", "md")
    result = chunks(source, "parent")
    first, = [c for c in result if "补交证明" in c.text]
    second, = [c for c in result if "提前两天" in c.text]
    assert first.parent_id != second.parent_id
    assert "第一条" in first.parent_text and "第二条" not in first.parent_text
    assert "第二条" in second.parent_text and "次年复审" not in second.parent_text
    assert second.heading_path == ("准入",) and "第二条" in second.section_path[-1]


def test_split_table_parents_retain_unit_and_footnote_origin_in_every_group():
    data = ("区域,面积（平方米）\n" + "".join(f"区域{i},{i + 10}\n" for i in range(25))
            + "注：不计水面。,\n")
    source = parsed(data, "csv")
    result = chunks(source, "title", parent_limit=85)
    origins = {c.parent_id for c in result}
    assert len(origins) > 1
    assert len({c.chunk_id for c in result}) == len(result)
    assert len([c for c in result if c.cells]) == 25
    for group in origins:
        members = [c for c in result if c.parent_id == group]
        note, = [c for c in members if not c.cells]
        assert note.locator.row == 27 and note.text == "注：不计水面。"
        assert len(note.parent_text) <= 85
        assert note.parent_text.count("面积（平方米）") == note.parent_text.count(note.text) == 1
        assert all(c.parent_text == note.parent_text for c in members)


@pytest.mark.parametrize("update", [
    {"document_id": "other"}, {"document_version": "v3"}, {"domain": "equipment"}
])
def test_same_raw_text_different_source_identity_cannot_share_ids(update):
    original, = chunks(parsed("甲乙丙"))
    revised, = chunks(parsed("甲乙丙", **update))
    different, = chunks(parsed("甲乙丁"))
    assert len({original.chunk_id, revised.chunk_id, different.chunk_id}) == 3
    assert len({original.parent_id, revised.parent_id, different.parent_id}) == 3


def test_unknown_strategy_or_invalid_budget_does_not_silently_fall_back():
    source = parsed("记录")
    with pytest.raises(ValueError):
        chunks(source, "unknown")
    with pytest.raises(ValueError):
        chunks(source, "title", parent_limit=0)


def test_every_prose_parent_restates_the_heading_once():
    source = parsed("# 花坛申请\n" + "请先提交原件。\n" * 25, "md")
    result = chunks(source, "parent", parent_limit=55)
    assert len({chunk.parent_id for chunk in result}) > 1
    assert all(chunk.parent_text.count("花坛申请") == 1 for chunk in result)
    assert all(len(chunk.parent_text) <= 55 for chunk in result)


def test_row_strategy_retains_exact_note_origin_without_copying_parent():
    source = parsed("项目,上限（元）\n种植,12\n养护,9\n注：不含税费。,\n", "csv")
    result = chunks(source, "row", parent_limit=12)
    note, = [c for c in result if not c.cells]
    assert note.original_text == "注：不含税费。" and note.locator.row == 4
    assert all(c.parent_id is None and not c.parent_text for c in result)
    assert all(c.locator.table_id == note.locator.table_id for c in result)


def parsed_layout(layout):
    blocks = layout.finish()
    source = "\n".join(b.original_text for b in blocks)
    return Parsed(document=parsed(source, title="轮值表", service_item="值班").document, blocks=blocks)


def continued_table(repeat):
    layout = Layout()
    layout.table([("部门", "值班时长（天）"), ("分厂", "4")], Locator(page_number=4),
                 title="表8 轮值", positions=(0.1, 0.5))
    rows = [("车队", "9"), ("仓库", "6")]
    if repeat:
        rows.insert(0, ("部门", "值班时长"))
    layout.table(rows, Locator(page_number=5), title="表8 轮值（续）", positions=(0.1, 0.5))
    layout.text("注：节假日另计。", Locator(page_number=5))
    return parsed_layout(layout)


@pytest.mark.parametrize("strategy", ["parent", "title", "summary", "questions"])
@pytest.mark.parametrize("repeat", [True, False])
def test_cross_page_parents_cite_the_physical_header_once_per_split(strategy, repeat):
    source = continued_table(repeat)
    original = source.blocks[0]
    result = chunks(source, strategy, parent_limit=38)
    rows = [c for c in result if c.cells]
    assert [c.cells for c in rows] == [("分厂", "4"), ("车队", "9"), ("仓库", "6")]
    assert len({row.parent_id for row in rows}) > 1
    assert len({c.chunk_id for c in result}) == len(result)
    for row in rows:
        family = [c for c in result if c.parent_id == row.parent_id]
        header, = [c for c in family if c.headers and not c.cells]
        assert header.document == row.document == source.document
        assert header.block_id == original.block_id and header.locator == original.locator
        assert header.locator.page_number == 4
        assert header.locator.page_range == row.locator.page_range == (4, 5)
        assert header.locator.table_id == row.locator.table_id
        assert header.headers == row.headers == ("部门", "值班时长（天）")
        assert header.units == row.units == ("", "天")
        assert header.text == header.original_text == original.original_text == "部门 | 值班时长（天）"
        assert header.parent_text == row.parent_text and len(row.parent_text) <= 38
        assert row.parent_text.count(header.text) == 1
        note, = [c for c in family if not c.headers]
        assert note.locator.page_number == 5 and note.text == "注：节假日另计。"


def test_cross_page_row_and_window_keep_their_own_header_behavior():
    source = continued_table(True)
    raw = chunks(source, "window")
    assert [c.text for c in raw] == [b.original_text for b in source.blocks]
    assert all(not c.parent_id and not c.headers and not c.locator.page_range for c in raw)
    rows = chunks(source, "row")
    assert [c.original_text for c in rows] == [b.original_text for b in source.blocks if b.kind != "table_header"]
    assert all(not c.parent_id and not c.parent_text for c in rows)


def test_cross_page_multilevel_headers_keep_physical_lines_and_expanded_labels():
    layout = Layout()
    layout.table([("部门", "轮值", "轮值"), ("部门", "日间（天）", "夜间（天）"), ("水厂", "8", "4")],
                 Locator(page_number=1), title="表6 排班", positions=(0.1, 0.4, 0.7), depth=2)
    layout.table([("仓库", "6", "3")], Locator(page_number=2),
                 title="表6 排班（续）", positions=(0.1, 0.4, 0.7))
    source = parsed_layout(layout)
    result = chunks(source)
    target, = [c for c in result if c.cells == ("仓库", "6", "3")]
    assert target.headers == ("部门", "轮值 / 日间（天）", "轮值 / 夜间（天）")
    headers = [c for c in result if c.headers and not c.cells]
    assert [h.text for h in headers] == ["部门 | 轮值 | 轮值", "部门 | 日间（天） | 夜间（天）"]
    for header, original in zip(headers, source.blocks[:2], strict=True):
        assert header.locator == original.locator and header.parent_id == target.parent_id
        assert header.headers == target.headers and header.units == target.units == ("", "天", "天")
        assert header.text == header.original_text and target.parent_text.count(header.text) == 1


def test_single_page_header_without_rows_does_not_split_prose():
    layout = Layout()
    page = Locator(page_number=1)
    layout.text("每月轮值。", page)
    layout.table([("部门", "值班时长（天）")], page)
    layout.text("另行通知。", page)
    first, last = chunks(parsed_layout(layout))
    assert first.parent_id == last.parent_id
    assert first.parent_text == "每月轮值。\n另行通知。"
