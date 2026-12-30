from hashlib import sha256
from io import BytesIO

import pytest
from openpyxl import Workbook
from rag_app.core.chunking import chunks
from rag_app.core.models import Document
from rag_app.core.parsing import parse_document
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

TITLE = "表9 登记事项"
HEADERS = ("业务", "条件", "凭证")
FIRST = ("初次登记", "审核通过", "受理回执")
NEXT = ("变更登记", "信息有误", "变更说明")
LAST = ("申请补证", "证件遗失", "遗失声明")


def parse(raw, extension):
    doc = Document(document_id="register", document_family_id="registry", document_number="L-7",
                   document_version="1", source_hash=sha256(raw).hexdigest(), title="登记办法",
                   filename=f"record.{extension}")
    record = parse_document(doc, raw)
    assert not record.needs_review
    return record, [block for block in record.blocks if block.kind == "table_row"]


def two_pages(second, *, title=TITLE + "（续）", chapter="", lines=()):
    stream = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(stream, pagesize=(430, 360), invariant=True)
    for page, rows in enumerate(((HEADERS, FIRST), second), 1):
        pdf.setFont("STSong-Light", 12)
        if page == 2 and chapter:
            pdf.drawString(20, 334, chapter)
        pdf.drawString(20, 300, TITLE if page == 1 else title)
        xs = (20, 135, 260, 410)
        pdf.grid(xs, [280 - i * 32 for i in range(len(rows) + 1)])
        for i, row in enumerate(rows):
            for x, cell in zip(xs, row):
                pdf.drawString(x + 6, 260 - i * 32, cell)
        if page == 2:
            for i, line in enumerate(lines):
                pdf.drawString(20, 168 - i * 17, line)
        pdf.drawString(340, 25, f"第{page}页")
        pdf.showPage()
    pdf.save()
    return parse(stream.getvalue(), "pdf")


@pytest.mark.parametrize("second", [(NEXT, LAST), (LAST, NEXT)])
def test_headerless_text_continuation_keeps_first_row_and_physical_locations(second):
    _, rows = two_pages(second)
    assert [r.cells for r in rows] == [FIRST, *second]
    assert [r.locator.page_number for r in rows] == [1, 2, 2]
    assert len({r.locator.row_id for r in rows}) == 3
    assert len({r.locator.table_id for r in rows}) == 1
    assert all(r.headers == HEADERS and r.locator.page_range == (1, 2) for r in rows)


@pytest.mark.parametrize("headers", [
    ("业务", "地区", "附件"), ("条件", "凭证", "业务"), ("类别", "地区", "附件"), ("类别", "地区", "金额（元）"),
    ("登记业务", "受理条件", "所需凭证"),
])
def test_changed_text_headers_start_a_separate_table_even_with_continuation_marker(headers):
    _, (a, b) = two_pages((headers, NEXT))
    assert a.locator.table_id != b.locator.table_id
    assert b.headers == headers


@pytest.mark.parametrize("title", [TITLE, "表10 登记事项（续）", "表9 变更清单（续）"])
def test_text_similarity_alone_does_not_authorize_header_inheritance(title):
    _, (a, b) = two_pages((NEXT, LAST), title=title)
    assert a.locator.table_id != b.locator.table_id
    assert b.headers == NEXT


@pytest.mark.parametrize("chapter", ["2. 备用事项", "3、其他事项"])
def test_numbered_section_prevents_reuse_of_identical_table_title(chapter):
    _, (a, b) = two_pages((HEADERS, NEXT), title=TITLE, chapter=chapter, lines=("注：仅限本节。",))
    assert a.locator.table_id != b.locator.table_id
    assert b.heading_path == (chapter,)
    assert not a.footnotes and b.footnotes == ("注：仅限本节。",)


def test_wrapped_exception_has_one_origin_and_stops_before_next_note_and_prose():
    lines = ("例外：缺少证明的，", "暂缓登记。", "注：原件当场退还。", "请至一楼咨询。")
    record, rows = two_pages((HEADERS, NEXT), lines=lines)
    notes = [b for b in record.blocks if b.kind == "footnote"]
    assert [b.original_text for b in notes] == ["\n".join(lines[:2]), lines[2]]
    assert all(b.locator.page_number == 2 for b in notes)
    assert all(r.footnotes == tuple(b.original_text for b in notes) for r in rows)
    assert any(b.kind == "text" and b.original_text == lines[3] for b in record.blocks)
    row = next(c for c in chunks(record) if c.cells == NEXT)
    assert notes[0].original_text in row.text and lines[3] not in row.parent_text


def test_loose_html_note_after_table_binds_once_before_following_paragraph():
    raw = """<section><h2>登记</h2><table><tr><th>业务</th><th>期限（天）</th></tr>
    <tr><td>补证</td><td>2</td></tr></table>注：节假日顺延。<p>服务大厅</p></section>""".encode()
    record, (row,) = parse(raw, "html")
    assert row.footnotes == ("注：节假日顺延。",)
    note, = [b for b in record.blocks if b.kind == "footnote"]
    assert note.locator.table_id == row.locator.table_id
    assert record.blocks[-1].original_text == "服务大厅"


def test_unmerged_excel_title_preserves_header_units_and_sparse_data():
    book = Workbook()
    book.active.append(["表8 受理期限"])
    book.active.append(["业务", "期限（天）"])
    book.active.append(["变更", 6])
    book.active.append(["补证"])
    stream = BytesIO()
    book.save(stream)
    record, rows = parse(stream.getvalue(), "xlsx")
    assert [r.cells for r in rows] == [("变更", "6"), ("补证", "")]
    assert [r.locator.cell_range for r in rows] == ["A3:B3", "A4:B4"]
    assert all(r.table_title == "表8 受理期限" and r.units == ("", "天") for r in rows)
    assert record.blocks[0].kind == "table_title" and record.blocks[0].locator.row == 1
