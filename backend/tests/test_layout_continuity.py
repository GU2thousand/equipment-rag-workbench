from hashlib import sha256
from io import BytesIO

import pytest
from rag_app.core.chunking import chunks
from rag_app.core.models import Document
from rag_app.core.parsing import parse_document
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

HEADERS = ("事项", "条件", "材料")
SHORT = (("新办", "在籍", "户口本"), ("补办", "遗失", "声明书"), ("变更", "迁入", "居住证"))
NOTE = "注：仅收原件。"


def read(data, ext):
    document = Document(document_id="list", document_family_id="forms", document_number="R-2",
                        document_version="1", source_hash=sha256(data).hexdigest(), title="登记清单",
                        filename=f"list.{ext}")
    parsed = parse_document(document, data)
    assert not parsed.needs_review
    return parsed, [b for b in parsed.blocks if b.kind == "table_row"]


def pages(first, second, *, chapter="", suffix="（续）"):
    stream = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(stream, pagesize=(420, 360), invariant=True)
    for page, rows in enumerate((first, second), 1):
        pdf.setFont("STSong-Light", 12)
        if page == 2 and chapter:
            pdf.drawString(20, 328, chapter)
        pdf.drawString(20, 298, "表3 登记清单" + (suffix if page == 2 else ""))
        xs = (20, 136, 255, 400)
        pdf.grid(xs, [280 - i * 36 for i in range(len(rows) + 1)])
        for i, row in enumerate(rows):
            for x, value in zip(xs, row):
                pdf.drawString(x + 5, 258 - i * 36, value)
        if page == 2:
            pdf.drawString(20, 124, NOTE)
        pdf.showPage()
    pdf.save()
    return read(stream.getvalue(), "pdf")


@pytest.mark.parametrize("second", [SHORT[1:], (HEADERS, *SHORT[1:]), SHORT[1:2]])
def test_short_text_continuation_preserves_physical_rows(second):
    parsed, rows = pages((HEADERS, SHORT[0]), second)
    expected = SHORT if len(second) > 1 else SHORT[:2]
    assert tuple(row.cells for row in rows) == expected
    assert all(row.headers == HEADERS and row.footnotes == (NOTE,) for row in rows)
    assert all(row.locator.page_range == (1, 2) for row in rows)
    assert len({row.locator.table_id for row in rows}) == 1
    assert [row.locator.page_number for row in rows] == [1] + [2] * (len(expected) - 1)
    assert [c.cells for c in chunks(parsed) if c.cells] == list(expected)


@pytest.mark.parametrize("labels", [
    ("登记类型", "适用人群", "受理机构"),
    ("服务名称", "办理地点", "咨询电话"),
])
def test_replacement_columns_do_not_become_equal_length_data(labels):
    first = ("初次申请", "材料齐全", "申请表单")
    second = ("初次申请", "街道居民", "办事大厅")
    _, rows = pages((HEADERS, first), (labels, second))
    assert [r.cells for r in rows] == [first, second]
    a, b = rows
    assert b.headers == labels and a.headers == HEADERS
    assert a.locator.table_id != b.locator.table_id
    assert not a.footnotes and b.footnotes == (NOTE,)


@pytest.mark.parametrize("chapter", ["2.1 备用机组", "5.2.3 分项登记", "3．2 补充登记"])
def test_decimal_section_stops_reused_table_and_units(chapter):
    first = (("项目", "期限（天）", "凭证"), ("新办", "3", "收据"))
    second = (("项目", "期限", "凭证"), ("换领", "4", "原件"))
    _, (a, b) = pages(first, second, chapter=chapter, suffix="")
    assert b.heading_path == (chapter,)
    assert a.locator.table_id != b.locator.table_id
    assert a.units[1] == "天" and not b.units[1]
    assert not a.footnotes and b.footnotes == (NOTE,)


@pytest.mark.parametrize("value", ["2.5 kW", "2.5 千瓦", "2.5千瓦"])
def test_decimal_measurement_is_not_a_section(value):
    parsed, _ = read(value.encode(), "txt")
    block, = parsed.blocks
    assert block.kind == "text" and block.original_text == value


@pytest.mark.parametrize("tail", [
    "注：逾期<strong>不予受理</strong>。",
    "<span>注：</span>逾期<em>不予<b>受理</b></em>。",
    "注：逾期<!--说明--><span hidden>准予</span>不予<a>受理</a>。",
])
def test_visible_inline_note_binds_once_and_stops_at_next_paragraph(tail):
    raw = f"""<section><table><tr><th>项目</th><th>期限（天）</th></tr>
    <tr><td>登记</td><td>3</td></tr><tr><td>变更</td><td>5</td></tr></table>{tail}
    <p>大厅地址</p></section>""".encode()
    parsed, rows = read(raw, "html")
    assert [r.cells for r in rows] == [("登记", "3"), ("变更", "5")]
    note, = [b for b in parsed.blocks if b.kind == "footnote"]
    assert note.original_text == "注：逾期不予受理。"
    assert all(row.footnotes == (note.original_text,) and row.locator.table_id == note.locator.table_id
               for row in rows)
    assert parsed.blocks[-1].original_text == "大厅地址"
    assert all(c.text.count(note.original_text) == 1 for c in chunks(parsed) if c.cells)
