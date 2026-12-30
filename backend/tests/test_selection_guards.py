from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.chunking import chunks
from rag_app.core.models import (
    Block,
    Document,
    Hit,
    Locator,
    Options,
    Parsed,
    Plan,
    Query,
)
from rag_app.core.pipeline import Workbench
from rag_app.core.selection import select_context
from rag_app.core.tables import Layout


def document(key, title, lines):
    return Document(
        document_id=key, document_family_id=key, document_number=key, document_version="1",
        domain="equipment", title=title, source_hash=sha256("\n".join(lines).encode()).hexdigest(),
    )


def guide(key, title, lines):
    return Parsed(document=document(key, title, lines), blocks=tuple(
        Block(block_id=f"b{i}", original_text=line, section_path=(str(i),))
        for i, line in enumerate(lines)
    ))


@pytest.mark.parametrize(("strategy", "top_k", "rerank"), [("row", 3, False), ("title", 10, True)])
def test_named_attributes_survive_higher_ranking_mentions_in_other_documents(strategy, top_k, rerank):
    question = "D46的K38工作压力、额定电压和重量"
    manual = guide("D46", "检测手册", ("K38 工作压力为4 kPa。", "K38 额定电压为5 V。", "K38 重量为3 kg。"))
    index = guide("D91", "盘点目录", tuple(f"{question}见记录{i}。" for i in range(15)))
    options = Options(strategy=strategy, top_k=top_k, final_k=3, rerank=rerank)
    result = Workbench((index, manual), options=options, today=date(2026, 2, 1)).ask(
        Query(question=question, domain="equipment")
    )
    assert result.plan.sources == ("D46",)
    assert {hit["document_id"] for hit in result.retrieval.trace["rrf"]} == {"D91"}
    assert result.answer.verified
    assert {(c.document_id, c.attribute) for c in result.answer.claims} == {
        ("D46", "工作压力"), ("D46", "额定电压"), ("D46", "重量"),
    }


@pytest.fixture
def table():
    layout = Layout()
    layout.table([("型号", "额定电压（V）"), ("K38", "5")], Locator(page_number=1),
                 title="表1 参数", positions=(0.1, 0.6))
    layout.table([("型号", "额定电压"), ("K38-Pro", "12")], Locator(page_number=2),
                 title="表1 参数（续）", positions=(0.1, 0.6))
    layout.text("注：干燥使用。", Locator(page_number=2))
    blocks = layout.finish()
    doc = document("D47", "测量仪", (b.original_text for b in blocks))
    return chunks(Parsed(document=doc, blocks=blocks))


def select_table(table, budget, **filters):
    query = Query(question="仪表参数", domain="equipment")
    plan = Plan(query=query, normalized=query.question, variants=(query.question,), **filters)
    hits = (Hit(chunk=table[1], score=1),)
    context, _ = select_context(hits, plan, Options(max_chars=budget), chunks=table)
    item, = context
    return item


def test_table_budget_keeps_all_original_members_with_one_header_and_note(table):
    expected = "型号 | 额定电压（V）\nK38 | 5\nK38-Pro | 12\n注：干燥使用。"
    item = select_table(table, len(expected))
    assert item.text == expected
    assert item.members == tuple(c.model_copy(update={"parent_text": ""}) for c in table)
    assert item.chunk in item.members
    expanded = "\n".join(c.text for c in table)
    assert select_table(table, len(expanded)).text == expanded


def test_compact_table_does_not_restore_an_excluded_model_or_trust_parent_text(table):
    pieces = tuple(c.model_copy(update={"parent_text": "其他页的记录"}) for c in table)
    item = select_table(pieces, len(table[1].text), models=("K38-Pro",))
    assert item.text == "型号 | 额定电压（V）\nK38-Pro | 12\n注：干燥使用。"
    assert {c.block_id for c in item.members} == {c.block_id for c in table[1:]}


@pytest.mark.parametrize("missing", ["header", "note", "original"])
def test_compaction_needs_physical_header_note_and_row(table, missing):
    first, second, header, note = table
    if missing == "original":
        second = second.model_copy(update={"original_text": ""})
    pieces = (first, second)
    if missing != "header":
        pieces += (header,)
    if missing != "note":
        pieces += (note,)
    item = select_table(pieces, len(second.text))
    assert item.text == second.text and not item.members


@pytest.mark.parametrize("negative", ["不要", "不能", "不应", "切勿"])
@pytest.mark.parametrize("rerank", [False, True])
def test_operating_ban_outlives_a_crowded_top_k(negative, rerank):
    action = "色彩舱出现异常时，先停止远程测试并通知值班人员。"
    ban = f"{negative}为补齐取证录像而重启色彩舱。"
    glossary = tuple(f"色彩舱异常处理，录像材料不齐，可以继续吗？记录第{i}册。" for i in range(1, 14))
    lines = (*glossary, "请注意审阅页码。", "警告灯颜色见面板。", action, ban)
    book = guide("D75", "色彩舱测试说明", lines)
    request = Query(question="查《色彩舱测试说明》，色彩舱异常时，录像材料不齐，可以继续吗？先如何处理？",
                    domain="equipment")
    opts = Options(top_k=5, final_k=3, strategy="row", rerank=rerank)
    result = Workbench((book,), options=opts).ask(request)
    texts = {e.text for e in result.retrieval.context}
    assert {action, ban} <= texts
    assert result.answer.verified
    assert {c.original_quote for c in result.answer.claims} == {action, ban}
    assert result.answer.answer.startswith(action)
    incomplete = guide("D75", "色彩舱测试说明", lines[:-1])
    rejected = Workbench((incomplete,), options=opts).ask(request)
    assert rejected.answer.status == "refused" and not rejected.answer.claims
    unrelated = f"{negative}覆盖录像，允许重启色彩舱。"
    other = guide("D75", "色彩舱测试说明", (*lines[:-1], unrelated))
    permitted = Workbench((other,), options=opts).ask(request)
    assert permitted.retrieval.context[0].text != unrelated
    assert permitted.answer.status == "refused" and not permitted.answer.claims
