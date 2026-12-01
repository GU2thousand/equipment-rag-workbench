import re
from collections import defaultdict

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import html
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pypdf import PdfReader

from .parsers.csv_parser import parse_csv


def block(text, locator, **metadata):
    return {"text": text, "locator": locator, **metadata}


def word_blocks(path):
    doc = Document(path)
    headings = {}
    paragraphs = tables = 0
    for body_index, child in enumerate(doc.element.body, 1):
        if child.tag == qn("w:p"):
            paragraphs += 1
            paragraph = Paragraph(child, doc)
            style = paragraph.style.name if paragraph.style else ""
            heading = re.fullmatch(r"Heading (\d+)", style)
            if heading:
                level = int(heading[1])
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = paragraph.text
            locator = {"kind": "docx", "body_index": body_index,
                       "paragraph_index": paragraphs, "heading_path": list(headings.values())}
            if paragraph.text.strip():
                yield block(paragraph.text, locator)
        elif child.tag == qn("w:tbl"):
            tables += 1
            table = Table(child, doc)
            cells = {}
            for row_number, row in enumerate(table.rows, 1):
                for column, cell in enumerate(row.cells, row.grid_cols_before + 1):
                    item = cells.setdefault(cell._tc, {
                        "text": cell.text, "row": row_number, "column": column,
                        "rowspan": 1, "colspan": cell.grid_span,
                    })
                    item["rowspan"] = row_number - item["row"] + 1
            content = list(cells.values())
            yield block("\n".join(cell["text"] for cell in content), {
                "kind": "docx", "body_index": body_index,
                "table_index": tables, "heading_path": list(headings.values()),
            }, cells=content)


def excel_blocks(path):
    with path.open("rb") as formulas, path.open("rb") as values:
        book = load_workbook(formulas)
        cached = load_workbook(values, data_only=True)
        try:
            for sheet in book.worksheets:
                merged = {cell: str(area) for area in sheet.merged_cells.ranges
                          for cell in [sheet.cell(area.min_row, area.min_col).coordinate]}
                for row in sheet.iter_rows():
                    for cell in row:
                        if cell.value is None:
                            continue
                        locator = {"kind": "xlsx", "sheet": sheet.title, "row": cell.row,
                                   "cell_range": merged.get(cell.coordinate, cell.coordinate)}
                        metadata = {"number_format": cell.number_format}
                        value = cell.value
                        if cell.data_type == "f":
                            result = cached[sheet.title][cell.coordinate].value
                            metadata.update(formula=getattr(value, "text", value), cached_value=result,
                                            cached_value_status="missing" if result is None else "present_unverified")
                            value = "公式结果未缓存" if result is None else result
                        formats = re.fullmatch(r"(0)(?:\.(0+))?%", cell.number_format)
                        text = (f"{value:.{len(formats[2] or '')}%}"
                                if formats and isinstance(value, (int, float)) and not isinstance(value, bool)
                                else str(value))
                        yield block(text, locator, **metadata)
        finally:
            book.close()
            cached.close()


def slide_blocks(path):
    presentation = Presentation(path)

    def shapes(items, slide_number, parents=()):
        for shape in items:
            trail = (*parents, shape.shape_id)
            if shape.has_table:
                text = "\n".join(" | ".join(cell.text for cell in row.cells) for row in shape.table.rows)
            else:
                text = shape.text if shape.has_text_frame else ""
            yield block(text, {"kind": "pptx", "slide": slide_number, "shape_id": shape.shape_id,
                               "shape_path": list(trail), "group_child": bool(parents)},
                        bounds_emu=[shape.left, shape.top, shape.width, shape.height])
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shapes(shape.shapes, slide_number, trail)

    for index, slide in enumerate(presentation.slides, 1):
        yield from shapes(slide.shapes, index)


def html_blocks(path):
    root = html.document_fromstring(path.read_bytes(), parser=html.HTMLParser(encoding="utf-8"))
    tree = root.getroottree()
    for node in root.xpath("//script|//style|//template|//noscript"):
        node.drop_tree()
    for node in root.xpath("//br"):
        node.tail = "\n" + (node.tail or "")
    tags = {"p", "li", "td", "th", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}
    nodes = [node for node in root.iter() if node.tag in tags
             and not any(child.tag in tags for child in node.iterdescendants())]
    for node in nodes or [root.find("body")]:
        if node is not None and (text := node.text_content().strip()):
            yield block(text, {"kind": "html", "xpath": tree.getpath(node),
                               "source_line_hint": node.sourceline})


def line_blocks(path, kind):
    headings = {}
    lines = []
    fence = None
    start = 0
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line) if kind == "md" else None
        if fence:
            lines.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        heading = re.match(r"^ {0,3}(#{1,6})\s+(.+)$", line) if kind == "md" else None
        if lines and (not line.strip() or heading or marker):
            yield line_block(lines, start, kind, headings)
            lines = []
        if not line.strip():
            continue
        if heading:
            level = len(heading[1])
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = heading[2]
        if not lines:
            start = number
        lines.append(line)
        if marker:
            fence = marker[1]
    if lines:
        yield line_block(lines, start, kind, headings)


def line_block(lines, start, kind, headings):
    locator = {"kind": kind, "line_start": start, "line_end": start + len(lines) - 1}
    if kind == "md":
        locator["section_path"] = list(headings.values())
    return block("\n".join(lines), locator)


def audit_source(path):
    kind = path.suffix.lower().lstrip(".")
    notes = []
    if kind == "pdf":
        with path.open("rb") as source:
            pages = PdfReader(source).pages
            blocks = [block("", {"kind": kind, "page_number": index},
                            width_pt=float(page.mediabox.width), height_pt=float(page.mediabox.height),
                            rotation=page.rotation)
                      for index, page in enumerate(pages, 1)]
        notes.append("本地核对页数、尺寸和旋转，正文使用 DocMind。")
    elif kind in {"png", "jpg", "jpeg"}:
        with Image.open(path) as image:
            blocks = [block("", {"kind": kind, "region": None}, width_px=image.width, height_px=image.height)]
        notes.append("本地只核对像素尺寸。")
    elif kind == "csv":
        blocks = parse_csv(path, "", path.name, "")
    else:
        readers = {"docx": word_blocks, "xlsx": excel_blocks, "pptx": slide_blocks,
                   "html": html_blocks, "md": lambda file: line_blocks(file, "md"),
                   "txt": lambda file: line_blocks(file, "txt")}
        blocks = list(readers[kind](path))
        if kind == "docx":
            notes.append("正文顺序，暂不覆盖页眉、页脚、文本框和图片。")
        if kind == "pptx":
            notes.append("形状按存储顺序列出，视觉阅读顺序可能不同。组内坐标使用组坐标系。")
    return {"format": kind, "blocks": blocks, "notes": notes}


def align(docmind_blocks, native_blocks):
    def normalize(text):
        return " ".join(text.split())

    by_text = defaultdict(list)
    for index, item in enumerate(native_blocks):
        if text := normalize(item["text"]):
            by_text[text].append(index)
    counts = dict.fromkeys(("matched", "ambiguous", "unmatched"), 0)
    rows = []
    for index, item in enumerate(docmind_blocks):
        candidates = by_text.get(normalize(item["text"]), [])
        status = {0: "unmatched", 1: "matched"}.get(len(candidates), "ambiguous")
        counts[status] += 1
        rows.append({"primary_index": index, "status": status, "native_indices": candidates})
    return {"counts": counts, "rows": rows}
