from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image
from rag_app.core.models import Document
from rag_app.core.parsing import Recognition, parse_document, review_queue
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas


def source(data, name="sample.pdf", **updates):
    return Document(
        document_id="stock-8", document_family_id="stock", document_number="S8",
        document_version="8", source_hash=sha256(data).hexdigest(),
        title="样本", filename=name, **updates,
    )


def grid_pdf(*, title="表3 设备规格（续表）", chapter="", unit="", label="功耗", left=28,
             gap=False, repeat=True):
    data = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(data, pagesize=(420, 320), invariant=True)
    for first in (True, False):
        if not first and gap:
            pdf.drawString(25, 255, "Other content")
            pdf.showPage()
        pdf.setFont("STSong-Light", 12)
        if not first and chapter:
            pdf.drawString(28, 290, chapter)
        pdf.drawString(28, 260, "表3 设备规格" if first else title)
        rows = [("型号", "功耗（W）", "容量（L）"), ("X200", "18", "5")] if first else [
            ("型号", label + unit, "容量"), ("X200-Pro", "30", "7"),
        ]
        if not first and not repeat:
            rows = rows[1:]
        xs = [28 if first else left, 150, 260, 390]
        pdf.grid(xs, [238 - i * 38 for i in range(len(rows) + 1)])
        for i, row in enumerate(rows):
            for x, cell in zip(xs, row):
                pdf.drawString(x + 4, 215 - i * 38, cell)
        if not first:
            pdf.drawString(28, 134, "注：低温环境下容量下降。")
        pdf.showPage()
    pdf.save()
    return data.getvalue()


@pytest.mark.parametrize("repeat", [True, False])
def test_real_pdf_continuation_keeps_header_unit_and_exception_origin(repeat):
    data = grid_pdf(repeat=repeat)
    parsed = parse_document(source(data), data)
    assert not parsed.needs_review
    first, second = [b for b in parsed.blocks if b.kind == "table_row"]
    assert first.cells == ("X200", "18", "5")
    assert second.cells == ("X200-Pro", "30", "7")
    assert first.headers == second.headers == ("型号", "功耗（W）", "容量（L）")
    assert first.units == second.units == ("", "W", "L")
    assert first.locator.table_id == second.locator.table_id
    assert first.locator.row_id != second.locator.row_id
    assert (first.locator.page_number, second.locator.page_number) == (1, 2)
    assert first.locator.page_range == second.locator.page_range == (1, 2)
    assert first.column_positions == second.column_positions
    assert first.footnotes == second.footnotes == ("注：低温环境下容量下降。",)
    note, = [b for b in parsed.blocks if b.kind == "footnote"]
    assert note.locator.table_id == first.locator.table_id
    assert note.locator.page_number == 2


@pytest.mark.parametrize("changes", [
    {"title": "表4 设备规格（续表）"},
    {"title": "表3 冷柜参数（续表）"},
    {"chapter": "第二章 其他产品"},
    {"left": 60},
    {"label": "压力"},
    {"unit": "（kW）"},
    {"gap": True},
])
def test_equal_width_is_insufficient_to_merge_pdf_tables(changes):
    data = grid_pdf(**changes)
    parsed = parse_document(source(data), data)
    first, second = [b for b in parsed.blocks if b.kind == "table_row"]
    assert first.locator.table_id != second.locator.table_id
    assert first.units[1] == "W" and second.units[1] != "W"
    assert not first.footnotes and second.footnotes


def test_html_hierarchical_header_and_rowspan_preserve_real_bindings():
    data = """<html><body><h1>分区</h1><script>ignored()</script><h2>北部</h2>
    <table><thead><tr><th rowspan="2">站点</th><th colspan="2">库存</th></tr>
    <tr><th>型号</th><th>容量（吨）</th></tr></thead>
    <tbody><tr><td rowspan="2">一号</td><td>X200</td><td>56</td></tr>
    <tr><td>X200-Pro</td><td>98</td></tr></tbody></table>
    <p>例外：雨季不适用。</p></body></html>""".encode()
    parsed = parse_document(source(data, "inventory.html"), data)
    assert all("ignored" not in block.original_text for block in parsed.blocks)
    a, b = [block for block in parsed.blocks if block.kind == "table_row"]
    assert a.headers == b.headers == ("站点", "库存 / 型号", "库存 / 容量（吨）")
    assert a.cells == ("一号", "X200", "56")
    assert b.cells == ("一号", "X200-Pro", "98")
    assert b.units == ("", "", "吨")
    assert b.heading_path == ("分区", "北部")
    assert b.footnotes == ("例外：雨季不适用。",)
    assert b.locator.page_number is None


def test_markdown_headings_and_physical_paragraph_locations():
    data = ("# 营业范围\n\n## 申请\n| 材料 | 份数（份） |\n|---|---:|\n"
            "| 证明 | 1 |\n\n核实有效期。").encode()
    parsed = parse_document(source(data, "steps.md"), data)
    row, = [b for b in parsed.blocks if b.cells == ("证明", "1")]
    assert row.headers == ("材料", "份数（份）")
    assert row.heading_path == ("营业范围", "申请")
    assert row.locator.paragraph_index == 5
    assert parsed.blocks[-1].locator.paragraph_index == 7
    assert parsed.blocks[-1].locator.page_number is None


def image_bytes(fmt):
    image = BytesIO()
    Image.new("RGB", (45, 25), (123, 61, 10)).save(image, fmt)
    return image.getvalue()


class SimulatedOCR:
    name = "simulated-ocr"
    version = "v1"

    def __init__(self, *, failures=0, confidence=0.95):
        self.requests = []
        self.failures = failures
        self.confidence = confidence

    def recognize(self, data, *, media_type, page_number):
        self.requests.append((sha256(data).hexdigest(), media_type, page_number))
        if len(self.requests) <= self.failures:
            raise TimeoutError("provider-internal-detail")
        return Recognition(text="图中记录 6 台", confidence=self.confidence, kind="chart")


def mixed_pdf():
    target = BytesIO()
    canvas = Canvas(target, pagesize=(400, 300), invariant=True)
    canvas.drawString(25, 180, "First page has native text.")
    canvas.showPage()
    canvas.drawInlineImage(Image.new("RGB", (320, 240), "black"), 20, 20)
    canvas.showPage()
    canvas.save()
    return target.getvalue()


def test_only_scanned_page_uses_simulated_ocr_and_retries():
    data = mixed_pdf()
    provider = SimulatedOCR(failures=1)
    parsed = parse_document(source(data), data, provider=provider)
    assert provider.requests == [(sha256(data).hexdigest(), "application/pdf", 2)] * 2
    assert "simulated-ocr" in parsed.provider
    assert not parsed.needs_review
    a, b = parsed.blocks
    assert a.original_text == "First page has native text." and a.locator.page_number == 1
    assert b.original_text == "图中记录 6 台" and b.locator.page_number == 2
    assert b.kind == "chart" and b.confidence == 0.95


@pytest.mark.parametrize("provider,expected", [
    (None, "ocr_unavailable"),
    (SimulatedOCR(failures=5), "ocr_failed"),
    (SimulatedOCR(confidence=0.4), "low_confidence"),
])
def test_incomplete_page_enters_review_queue_without_caching(tmp_path, provider, expected):
    data = mixed_pdf()
    parsed = parse_document(source(data), data, cache_dir=tmp_path, provider=provider)
    assert parsed.needs_review and not list(tmp_path.iterdir())
    assert "provider-internal-detail" not in parsed.model_dump_json()
    review, = review_queue((parsed,))
    assert review.document_id == "stock-8"
    assert review.locator.page_number == 2 and review.reason == expected
    assert any("First page" in b.original_text for b in parsed.blocks)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_cache_uses_content_and_provider_version_never_privilege_metadata(tmp_path, fmt):
    data = image_bytes(fmt)
    private = source(data, "file." + fmt.lower(), visibility="restricted", roles=("internal",))
    public = private.model_copy(update={"document_id": "other", "visibility": "public", "roles": ()})
    provider = SimulatedOCR()
    first = parse_document(private, data, cache_dir=tmp_path, provider=provider)
    cache, = tmp_path.iterdir()
    assert "stock-8" not in cache.read_text()
    assert "internal" not in cache.read_text()
    assert "restricted" not in cache.read_text()
    next_doc = parse_document(public, data, cache_dir=tmp_path, provider=provider)
    assert next_doc.document == public and first.blocks == next_doc.blocks
    assert provider.requests == [(private.source_hash, "image/" + fmt.lower(), None)]
    cache.write_text("broken")
    assert parse_document(private, data, cache_dir=tmp_path, provider=provider) == first
    provider.version = "v2"
    parse_document(private, data, cache_dir=tmp_path, provider=provider)
    assert len(provider.requests) == 3


def test_hash_and_type_checks_precede_cache_and_provider_invocation(tmp_path):
    data = image_bytes("PNG")
    provider = SimulatedOCR()
    doc = source(data, "fake.pdf")
    with pytest.raises(ValueError):
        parse_document(doc, data, provider=provider, cache_dir=tmp_path)
    with pytest.raises(ValueError):
        parse_document(doc, b"%PDF-different", provider=provider, cache_dir=tmp_path)
    assert not provider.requests and not list(tmp_path.iterdir())


def package_bytes(file):
    stream = BytesIO()
    file.save(stream)
    return stream.getvalue()


def test_word_table_declared_merges_preserve_row_binding_and_heading():
    from docx import Document as Word

    file = Word()
    file.add_heading("参数", 1)
    file.add_paragraph("使用条件")
    table = file.add_table(rows=4, cols=3)
    table.cell(0, 0).merge(table.cell(1, 0)).text = "型号"
    table.cell(0, 1).merge(table.cell(0, 2)).text = "尺寸"
    table.cell(1, 1).text = "长（mm）"
    table.cell(1, 2).text = "宽（mm）"
    table.cell(2, 0).merge(table.cell(3, 0)).text = "X200"
    for i in [2, 3]:
        table.cell(i, 1).text = str(i * 5)
        table.cell(i, 2).text = str(i * 6)
    file.add_paragraph("注：外壳未计入。")
    data = package_bytes(file)
    parsed = parse_document(source(data, "specs.docx"), data)
    first, second = [b for b in parsed.blocks if b.kind == "table_row"]
    assert first.headers == ("型号", "尺寸 / 长（mm）", "尺寸 / 宽（mm）")
    assert first.cells == ("X200", "10", "12") and second.cells == ("X200", "15", "18")
    assert first.units == ("", "mm", "mm")
    assert second.heading_path == ("参数",)
    assert second.footnotes == ("注：外壳未计入。",)
    assert second.locator.row == 4 and second.locator.page_number is None
    assert parsed.blocks[1].locator.paragraph_index == 1


def test_workbook_merged_header_and_rows_exact_ranges_and_sheets():
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "仓库"
    sheet.append(["型号", "指标", None])
    sheet.append([None, "长度（mm）", "合格率（%）"])
    sheet.append(["X200", 112, 0.89])
    sheet.append([None, 123, 0.97])
    sheet.append(["注：尺寸为抽检值。"])
    sheet.merge_cells("A1:A2")
    sheet.merge_cells("B1:C1")
    sheet.merge_cells("A3:A4")
    sheet.merge_cells("A5:C5")
    sheet["C3"].number_format = sheet["C4"].number_format = "0.0%"
    other = book.create_sheet("分店")
    other.append(["型号", "长度（mm）"])
    other.append(["X200-Pro", 900])
    data = package_bytes(book)
    parsed = parse_document(source(data, "stock.xlsx"), data)
    first, second, third = [b for b in parsed.blocks if b.kind == "table_row"]
    assert first.headers == ("型号", "指标 / 长度（mm）", "指标 / 合格率（%）")
    assert first.cells == ("X200", "112", "89.0%") and second.cells == ("X200", "123", "97.0%")
    assert first.units == ("", "mm", "%")
    assert second.locator.sheet_name == "仓库"
    assert second.locator.cell_range == "A4:C4" and second.locator.row == 4
    assert second.footnotes == ("注：尺寸为抽检值。",)
    assert third.locator.table_id != first.locator.table_id
    assert third.locator.sheet_name == "分店"
    assert third.cells == ("X200-Pro", "900") and not third.footnotes


def test_workbook_formulas_not_executed_or_presented_as_verified_values():
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["型号", "总计"])
    book.active.append(["L8", "=SUM(2,3)"])
    data = package_bytes(book)
    parsed = parse_document(source(data, "summary.xlsx"), data)
    assert parsed.needs_review and "SUM" not in parsed.model_dump_json()
    assert review_queue((parsed,))[0].reason == "unverified_formula"


def test_slide_table_and_chart_have_distinct_locations_and_sources():
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    file = Presentation()
    first, second = [file.slides.add_slide(file.slide_layouts[6]) for _ in range(2)]
    table = first.shapes.add_table(2, 2, 0, 0, Inches(5), Inches(2)).table
    for r, row in enumerate([("项目", "用量（升）"), ("浇灌", "9")]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    first.shapes.add_textbox(0, Inches(3), Inches(6), Inches(1)).text = "注：仅限秋季。"
    chart_data = CategoryChartData()
    chart_data.categories = ["四月", "五月"]
    chart_data.add_series("用量", (11, 14))
    second.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, 0, 0, Inches(7), Inches(5), chart_data)
    data = package_bytes(file)
    parsed = parse_document(source(data, "usage.pptx"), data)
    row, = [b for b in parsed.blocks if b.kind == "table_row"]
    assert row.cells == ("浇灌", "9") and row.units == ("", "升")
    assert row.locator.slide_number == 1 and row.footnotes == ("注：仅限秋季。",)
    chart, = [b for b in parsed.blocks if b.kind == "chart"]
    assert chart.locator.slide_number == 2
    assert all(x in chart.original_text for x in ("用量", "四月", "11", "五月", "14"))


def test_csv_quoted_values_note_and_plain_text_after_table():
    data = ('\ufeff项目,单价（元）\r\n"橡胶,软",32\r\n注：运费另计。,\r\n'
            '办理须知,\r\n请先申请。,\r\n').encode()
    parsed = parse_document(source(data, "sample.csv"), data)
    row, = [b for b in parsed.blocks if b.kind == "table_row"]
    assert row.headers == ("项目", "单价（元）")
    assert row.cells == ("橡胶,软", "32")
    assert row.footnotes == ("注：运费另计。",)
    assert row.locator.row == 2
    assert parsed.blocks[-1].original_text == "请先申请。"


@pytest.mark.parametrize("extension,payload", [
    ("docx", b'<!DOCTYPE x [<!ENTITY a "z">]><x>&a;</x>'),
    ("xlsx", b'<worksheet><mergeCells><mergeCell ref="A1:Z900000"/></mergeCells></worksheet>'),
])
def test_reject_unsafe_xml_and_extreme_grid_before_parsing(tmp_path, extension, payload):
    from zipfile import ZipFile

    data = BytesIO()
    with ZipFile(data, "w") as archive:
        if extension == "docx":
            archive.writestr("word/document.xml", payload)
        else:
            archive.writestr("xl/workbook.xml", "<workbook/>")
            archive.writestr("xl/worksheets/sheet1.xml", payload)
    raw = data.getvalue()
    with pytest.raises(ValueError):
        parse_document(source(raw, "unsafe." + extension), raw, cache_dir=tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("title,expected", [
    ("性能 / 重量 kg", "kg"),
    ("性能 / 噪声 dB(A)", "dB(A)"),
    ("声压级(dB(A))", "dB(A)"),
    ("噪声（dB(A)）", "dB(A)"),
    ("最大功率（kW）", "kW"),
    ("排量 m³/h", "m³/h"),
    ("电流（A）", "A"),
    ("型号 X200", ""),
])
def test_equipment_unit_extraction_keeps_qualifiers(title, expected):
    data = f"型号,{title}\nS32,9\n".encode()
    parsed = parse_document(source(data, "specs.csv"), data)
    row, = [b for b in parsed.blocks if b.kind == "table_row"]
    assert row.units == ("", expected)


def test_quarantine_formula_sheet_without_publishing_any_values_from_it():
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "待核实"
    book.active.append(["仓库", "合计"])
    book.active.append(["待核实库存", "=2*3"])
    stock = book.create_sheet("设备指标")
    stock.append(["型号", "额定电压（V）"])
    stock.append(["A500", 220])
    data = package_bytes(book)
    parsed = parse_document(source(data, "multi.xlsx"), data)
    assert not parsed.needs_review
    assert all(b.locator.sheet_name == "设备指标" for b in parsed.blocks)
    assert [b.cells for b in parsed.blocks if b.kind == "table_row"] == [("A500", "220")]
    item, = review_queue((parsed,))
    assert item.reason == "unverified_formula" and item.locator.sheet_name == "待核实"


def test_isolated_merged_prose_survives_formula_table_quarantine(tmp_path):
    from openpyxl import Workbook
    from rag_app.core.chunking import chunks

    book = Workbook()
    sheet = book.active
    sheet.title = "交接"
    sheet.append(["盘点表"])
    sheet.append(["批次", "库存", "合计"])
    sheet.append(["K37", 493, "=SUM(B3:B4)"])
    sheet.append(["K38", 278])
    sheet.append(["注：数量待核对。"])
    notes = {7: "送货请使用北门。", 8: "请先到门卫处登记。", 10: "周末请提前预约。"}
    for row, text in notes.items():
        sheet[f"A{row}"] = text
    for row in (1, 5, *notes):
        sheet.merge_cells(f"A{row}:H{row}")
    data = package_bytes(book)
    parsed = parse_document(source(data, "notes.xlsx"), data, cache_dir=tmp_path)
    assert not parsed.needs_review and not list(tmp_path.iterdir())
    assert parsed.warnings == ("unverified_formula:交接",)
    review, = review_queue((parsed,))
    assert review.reason == "unverified_formula" and review.locator.sheet_name == "交接"
    assert [b.original_text for b in parsed.blocks] == list(notes.values())
    for strategy in ("window", "row", "parent", "title", "summary", "questions"):
        parts = chunks(parsed, strategy)
        assert [c.original_text for c in parts] == list(notes.values())
        for part, row in zip(parts, notes, strict=True):
            assert part.locator.sheet_name == "交接" and part.locator.row == row
            assert part.locator.cell_range == f"A{row}:H{row}" and part.locator.table_id is None
            assert not part.cells and not part.headers and not part.footnotes
            assert all(value not in part.model_dump_json() for value in ("盘点表", "库存", "K37", "K38", "SUM", "待核对"))


@pytest.mark.parametrize("span,value", [
    (None, "未合并单元格。"),
    ("A4:B4", "只合并了部分列。"),
    ("A4:C5", "合并到下一行。"),
    ("A4:C4", 120),
    ("A4:C4", "120.00"),
    ("A4:C4", "=SUM(B2:C2)"),
    ("A4:C4", " =SUM(B2:C2)"),
])
def test_formula_sheet_rejects_mixed_or_non_prose_sections(span, value):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["批次", "单价", "金额"])
    sheet.append(["K9", 60, "=B2*2"])
    sheet["A4"] = value
    if span:
        sheet.merge_cells(span)
    sheet["A7"] = "本批次结果如下。"
    sheet.merge_cells("A7:C7")
    sheet["B8"] = 120
    data = package_bytes(book)
    parsed = parse_document(source(data, "amounts.xlsx"), data)
    assert parsed.needs_review and not parsed.blocks
    assert parsed.warnings == ("unverified_formula:Sheet",)


def test_array_formula_range_cannot_supply_a_merged_note():
    from openpyxl import Workbook
    from openpyxl.worksheet.formula import ArrayFormula

    book = Workbook()
    sheet = book.active
    sheet["A1"] = ArrayFormula("A1:A4", "=D1:D4")
    sheet["A4"] = "结果待复核。"
    sheet.merge_cells("A4:C4")
    data = package_bytes(book)
    parsed = parse_document(source(data, "array.xlsx"), data)
    assert parsed.needs_review and not parsed.blocks
    assert parsed.warnings == ("unverified_formula:Sheet",)


def test_merged_notes_on_formula_sheet_have_a_text_budget():
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet["A1"] = "=1+1"
    for i in range(3, 66):
        sheet[f"A{i}"] = "字" * 32_000
        sheet.merge_cells(f"A{i}:B{i}")
    data = package_bytes(book)
    with pytest.raises(ValueError):
        parse_document(source(data, "oversized.xlsx"), data)


def test_pdf_footnote_on_next_page_survives_printed_page_numbers():
    from rag_app.core.chunking import chunks

    data = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(data, pagesize=(420, 300), invariant=True)
    pdf.setFont("STSong-Light", 11)
    pdf.drawString(24, 260, "表2 温度表")
    pdf.grid((24, 160, 300), (220, 184, 148))
    for x, y, value in [(29, 194, "编号"), (170, 194, "温度（℃）"), (29, 160, "A6"), (170, 160, "24")]:
        pdf.drawString(x, y, value)
    pdf.drawString(290, 20, "第1页  共2页")
    pdf.showPage()
    pdf.setFont("STSong-Light", 11)
    pdf.drawString(24, 260, "例外：冬季不适用。")
    pdf.showPage()
    pdf.save()
    raw = data.getvalue()
    parsed = parse_document(source(raw), raw)
    row, = [b for b in parsed.blocks if b.kind == "table_row"]
    assert row.footnotes == ("例外：冬季不适用。",)
    row_chunk, note = [c for c in chunks(parsed) if c.locator.table_id == row.locator.table_id]
    assert row_chunk.locator.page_number == 1 and note.locator.page_number == 2
    assert note.parent_id == row_chunk.parent_id and note.original_text in row_chunk.parent_text


def test_native_pdf_multilevel_header_and_vertical_merge():
    data = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(data, pagesize=(460, 330), invariant=True)
    pdf.setFont("STSong-Light", 11)
    pdf.drawString(20, 278, "表6 样品")
    pdf.grid((20, 155, 415), (250, 185, 120))
    pdf.line(155, 217, 415, 217)
    pdf.line(155, 152, 415, 152)
    pdf.line(285, 217, 285, 120)
    for x, y, value in [
        (45, 214, "系列"), (179, 226, "技术参数"), (171, 196, "型号"), (300, 196, "压力 bar"),
        (45, 149, "标准"), (170, 165, "LX2"), (300, 165, "8"), (170, 133, "LX4"), (300, 133, "9"),
    ]:
        pdf.drawString(x, y, value)
    pdf.showPage()
    pdf.save()
    raw = data.getvalue()
    parsed = parse_document(source(raw), raw)
    first, second = [b for b in parsed.blocks if b.kind == "table_row"]
    assert first.headers == ("系列", "技术参数 / 型号", "技术参数 / 压力 bar")
    assert first.cells == ("标准", "LX2", "8")
    assert second.cells == ("标准", "LX4", "9")
    assert second.units == ("", "", "bar")


def test_csv_empty_cell_stays_bound_to_its_row():
    data = "型号,容量（升）\nC7,\nC8,14\n".encode()
    parsed = parse_document(source(data, "units.csv"), data)
    assert [b.cells for b in parsed.blocks if b.kind == "table_row"] == [("C7", ""), ("C8", "14")]


def test_reject_inconsistent_csv_and_oversized_markup():
    for filename, data in [("issue.csv", b"a,b\nx\n"), ("issue.csv", b"a,b\nx,y,z\n"),
                           ("issue.html", b'<table><tr><td colspan="1000000000">broken</td></tr></table>')]:
        with pytest.raises(ValueError):
            parse_document(source(data, filename), data)


def test_plain_text_cannot_be_mistaken_for_a_table_caption():
    from rag_app.core.chunking import chunks

    data = "表格请在二楼领取。\n第二条 受理条件\n不得空缺。".encode()
    parsed = parse_document(source(data, "notice.txt"), data)
    assert any("二楼领取" in c.original_text for c in chunks(parsed))


def test_cached_valid_json_damage_causes_reparse(tmp_path):
    raw = "核定额度为15元。".encode()
    doc = source(raw, "terms.txt")
    fresh = parse_document(doc, raw, cache_dir=tmp_path)
    cache, = tmp_path.iterdir()
    cache.write_text(cache.read_text().replace("15元", "70元"))
    assert parse_document(doc, raw, cache_dir=tmp_path) == fresh


def test_no_format_hint_uses_magic_and_large_or_binary_text_is_rejected():
    image = image_bytes("JPEG")
    provider = SimulatedOCR()
    assert parse_document(source(image, ""), image, provider=provider).blocks[0].kind == "chart"
    assert provider.requests[0][1] == "image/jpeg"
    for raw in (b"binary\x00", b"x" * (16 * 1024 * 1024 + 1)):
        with pytest.raises(ValueError):
            parse_document(source(raw, "sample.txt"), raw)


def test_markdown_fence_preserves_table_like_code_without_synthetic_rows():
    fence = "```"
    raw = f"# 示例\n{fence}\n| A | B |\n| --- | --- |\n| x | y |\n{fence}\n正常段落".encode()
    parsed = parse_document(source(raw, "note.md"), raw)
    assert not any(b.cells for b in parsed.blocks)
    assert parsed.blocks[-1].original_text == "正常段落"
    assert parsed.blocks[-1].heading_path == ("示例",)
