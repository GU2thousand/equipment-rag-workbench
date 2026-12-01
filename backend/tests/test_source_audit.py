from rag_app.source_audit import align, audit_source


def test_markdown_physical_lines_include_blank_lines_in_code_fences(tmp_path):
    source = tmp_path / "source.md"
    source.write_text("# Heading\n\n```text\nfirst\n\nlast\n```\n", encoding="utf-8")
    blocks = audit_source(source)["blocks"]
    fenced = next(block for block in blocks if "first" in block["text"])
    assert fenced["locator"]["line_start"] == 3
    assert fenced["locator"]["line_end"] == 7
    assert fenced["locator"]["section_path"] == ["Heading"]


def test_alignment_distinguishes_unique_repeated_and_missing_text():
    primary = [{"text": text} for text in ("one", "two", "absent")]
    native = [{"text": text} for text in ("one", "two", "two")]
    assert align(primary, native)["counts"] == {
        "matched": 1, "ambiguous": 1, "unmatched": 1,
    }


def test_pdf_page_geometry(tmp_path):
    from pypdf import PdfWriter
    from rag_app.parsers.docmind_parser import normalize_layouts

    source = tmp_path / "source.pdf"
    writer = PdfWriter()
    writer.add_blank_page(320, 480).rotate(90)
    writer.write(source)
    page, = audit_source(source)["blocks"]
    assert page["locator"]["page_number"] == 1
    assert (page["width_pt"], page["height_pt"], page["rotation"]) == (320, 480, 90)
    primary, = normalize_layouts([{"pageNum": 0, "index": 7}], "id", "pdf", "sha")
    assert primary["locator"] == {"kind": "pdf", "page_number": 1, "block_index": 7, "precision": "block"}


def test_docx_body_order_and_merged_cells(tmp_path):
    from docx import Document

    source = tmp_path / "source.docx"
    document = Document()
    document.add_heading("Heading", 1)
    document.add_paragraph("Paragraph")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(1, 1)).text = "merged"
    document.save(source)
    _, paragraph, native_table = audit_source(source)["blocks"]
    assert paragraph["locator"] == {"kind": "docx", "body_index": 2,
                                    "paragraph_index": 2, "heading_path": ["Heading"]}
    assert native_table["locator"]["table_index"] == 1
    assert "page_number" not in native_table["locator"]
    assert native_table["cells"] == [{"text": "merged", "row": 1, "column": 1,
                                      "rowspan": 2, "colspan": 2}]


def test_xlsx_formula_without_cache_and_percentage(tmp_path):
    from openpyxl import Workbook

    source = tmp_path / "source.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "报价算例"
    sheet["A1"] = "=1+1"
    sheet["B2"] = 0.005
    sheet["B2"].number_format = "0.0%"
    book.save(source)
    formula, percent = audit_source(source)["blocks"]
    assert formula["locator"] == {"kind": "xlsx", "sheet": "报价算例", "row": 1, "cell_range": "A1"}
    assert formula["formula"] == "=1+1"
    assert formula["cached_value_status"] == "missing" and formula["cached_value"] is None
    assert percent["text"] == "0.5%"


def test_pptx_group_child_locator(tmp_path):
    from pptx import Presentation
    from pptx.util import Inches

    source = tmp_path / "source.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    shape = group.shapes.add_textbox(0, 0, Inches(1), Inches(1))
    shape.text = "Child"
    presentation.save(source)
    _, child = audit_source(source)["blocks"]
    assert child["locator"] == {"kind": "pptx", "slide": 1, "shape_id": shape.shape_id,
                                "shape_path": [group.shape_id, shape.shape_id], "group_child": True}


def test_png_and_jpg_dimensions(tmp_path):
    from PIL import Image

    for suffix in ("png", "jpg"):
        source = tmp_path / f"source.{suffix}"
        Image.new("RGB", (8, 5)).save(source)
        native, = audit_source(source)["blocks"]
        assert native["locator"] == {"kind": suffix, "region": None}
        assert native["width_px"] == 8 and native["height_px"] == 5


def test_html_br_preserves_newline_and_ignores_script(tmp_path):
    source = tmp_path / "source.html"
    source.write_text("<p>one<br>two</p><script>ignored()</script>", encoding="utf-8")
    native, = audit_source(source)["blocks"]
    assert native["text"] == "one\ntwo"
    assert native["locator"]["xpath"] == "/html/body/p"
    assert native["locator"]["source_line_hint"] == 1


def test_txt_uses_physical_line_numbers(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("\na\nb\n\nc\n", encoding="utf-8")
    first, second = audit_source(source)["blocks"]
    assert first["locator"] == {"kind": "txt", "line_start": 2, "line_end": 3}
    assert second["locator"]["line_start"] == 5


def test_csv_locator_start_excludes_header(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("id,value\none,\n", encoding="utf-8-sig")
    native, = audit_source(source)["blocks"]
    assert native["locator"] == {"kind": "csv", "row": 1, "header": True}
    assert native["text"] == "id: one; value: "
