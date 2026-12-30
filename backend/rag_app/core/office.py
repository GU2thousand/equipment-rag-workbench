"""Native OOXML and CSV readers. Documents stay in memory, including ZIP members."""

import csv
import re
from io import BytesIO, StringIO
from itertools import groupby
from xml.etree.ElementTree import fromstring
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from ..source_audit import word_blocks
from .models import Locator
from .tables import (
    FOOTNOTE,
    MAX_CELLS,
    MAX_CHARS,
    MAX_COLUMNS,
    Layout,
    expand,
    is_caption,
)

_MAIN = {"word/document.xml": "docx", "ppt/presentation.xml": "pptx", "xl/workbook.xml": "xlsx"}


def _check_xml(data: bytes) -> None:
    if b"\0" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("unsafe Office XML")
    root = fromstring(data)
    if root.tag.rsplit("}", 1)[-1] == "worksheet":
        area = 0
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] == "mergeCell":
                a, b, c, d = range_boundaries(element.get("ref"))
                area += (d - b + 1) * (c - a + 1)
                if not (1 <= a <= c <= MAX_COLUMNS and 1 <= b <= d <= MAX_CELLS) or area > MAX_CELLS:
                    raise ValueError("oversized worksheet merge")
    elif root.tag.rsplit("}", 1)[-1] == "document":
        for item in root.iter():
            if item.tag.endswith("}gridSpan") and int(next(iter(item.attrib.values()))) > MAX_COLUMNS:
                raise ValueError("oversized Word table")


def office_format(data: bytes) -> str:
    try:
        with ZipFile(BytesIO(data)) as file:
            files = file.infolist()
            if len(files) > 1024 or sum(f.file_size for f in files) > 48 * 1024 * 1024:
                raise ValueError("oversized archive")
            names = set(file.namelist())
            roots = names.intersection(_MAIN)
            if len(roots) != 1 or len(names) != len(files):
                raise ValueError("ambiguous Office archive")
            for name in names:
                if (name.startswith(("/", "xl/externalLinks/")) or ".." in name.split("/") or "\\" in name
                        or (name.lower().endswith(".bin") and "/printerSettings/" not in name)):
                    raise ValueError("unsafe archive member")
                if name.lower().endswith((".xml", ".rels")):
                    _check_xml(file.read(name))
            return _MAIN[roots.pop()]
    except (BadZipFile, RuntimeError, KeyError, TypeError, OSError, SyntaxError) as exc:
        raise ValueError("invalid Office archive") from exc


def _word(layout: Layout, data: bytes) -> None:
    for part in word_blocks(BytesIO(data)):
        origin = part["locator"]
        if "cells" not in part:
            depth = origin["heading_path"]
            level = len(depth) if depth and depth[-1] == part["text"] else None
            layout.text(part["text"], Locator(paragraph_index=origin["paragraph_index"] - 1), level=level)
            continue
        cells = part["cells"]
        height = max((c["row"] + c["rowspan"] - 1 for c in cells), default=0)
        rows = [[] for _ in range(height)]
        for cell in cells:
            rows[cell["row"] - 1].append((cell["text"], cell["rowspan"], cell["colspan"]))
        grid, depth = expand(rows)
        layout.table(grid, Locator(), depth=depth)


def _slide(layout: Layout, shapes, at: Locator) -> None:
    for shape in sorted(shapes, key=lambda s: (s.top or 0, s.left or 0)):
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            _slide(layout, shape.shapes, at)
        elif shape.has_table:
            rows = [[(c.text, c.span_height, c.span_width) for c in row.cells if not c.is_spanned]
                    for row in shape.table.rows]
            grid, depth = expand(rows)
            layout.table(grid, at, depth=depth)
        elif shape.has_chart:
            chart = shape.chart
            lines = [chart.chart_title.text_frame.text] if chart.has_title else []
            for plot in chart.plots:
                categories = [c.label for c in plot.categories]
                for series in plot.series:
                    if len(categories) != len(series.values):
                        layout.warnings.append("unsupported_chart")
                        continue
                    for category, value in zip(categories, series.values):
                        if value is not None:
                            lines.append(f"{series.name} | {category} | {value}")
            layout.text("\n".join(lines), at, kind="chart")
        elif shape.has_text_frame:
            layout.text(shape.text, at)


def _records(layout: Layout, records: list[tuple[Locator, tuple[str, ...]]], *,
             labels: set[int], grouped: set[int], csv_input=False) -> None:
    rows = []
    origins = []

    def flush():
        if rows:
            layout.table(rows, origins[0], locations=origins, depth=2 if origins[0].row in grouped else 1)
            rows.clear()
            origins.clear()

    trailer = False
    for at, values in records:
        first_only = bool(values and values[0] and not any(values[1:]))
        trailer = first_only and (trailer or bool(FOOTNOTE.match(values[0])))
        caption = first_only and not rows and at.sheet_name and is_caption(values[0])
        single = trailer or at.row in labels or caption or (len(values) == 1 and not rows)
        if single or not any(values):
            flush()
            if any(values):
                layout.text(next(value for value in values if value), at)
            continue
        if rows and len(rows[0]) != len(values):
            raise ValueError("inconsistent records")
        if csv_input and not rows and (not all(values) or len(set(values)) != len(values)):
            raise ValueError("invalid CSV header")
        rows.append(values)
        origins.append(at)
    flush()


def _csv(layout: Layout, data: bytes) -> None:
    records = []
    count = 0
    body = StringIO(data.decode("utf-8-sig"), newline="")
    for i, row in enumerate(csv.reader(body, strict=True), 1):
        count += len(row)
        if len(row) > MAX_COLUMNS or count > MAX_CELLS or i > MAX_CELLS:
            raise ValueError("oversized CSV")
        row = tuple(s.strip() for s in row)
        records.append((Locator(row=i), row))
    _records(layout, records, labels=set(), grouped=set(), csv_input=True)


def _display(cell) -> str:
    if cell.data_type == "f" or cell.value is None:
        return ""
    if (style := re.fullmatch(r"0(?:\.(0+))?%", cell.number_format)) and isinstance(cell.value, (float, int)):
        return f"{cell.value:.{len(style[1] or '')}%}"
    return str(cell.value).strip()


def _isolated_prose(layout: Layout, sheet, width: int) -> None:
    """Accept only blank-separated sections consisting entirely of full-width text rows."""
    if width < 2:
        return
    occupied = set()
    merged = {}
    for area in sheet.merged_cells.ranges:
        first, top, last, bottom = area.bounds
        if top != bottom:
            occupied.update(range(top, bottom + 1))
        elif first == 1 and last == width:
            merged[top] = str(area)
    if not merged:
        return
    prose = {}
    size = 0
    for i, row in enumerate(sheet.iter_rows(), 1):
        if any(c.data_type == "f" and not isinstance(c.value, str) for c in row):
            return
        if any(c.value is not None for c in row):
            occupied.add(i)
        anchor = row[0]
        if i not in merged or anchor.data_type != "s" or not anchor.value:
            continue
        size += len(anchor.value)
        if size > MAX_CHARS:
            raise ValueError("oversized worksheet text")
        value = anchor.value.strip()
        if not value.startswith("=") and any(c.isalpha() for c in value):
            prose[i] = value
    for present, group in groupby(range(1, sheet.max_row + 1), occupied.__contains__):
        if not present:
            continue
        numbers = tuple(group)
        if all(i in prose for i in numbers):
            for i in numbers:
                layout.text(prose[i], Locator(sheet_name=sheet.title, row=i, cell_range=merged[i]))


def _excel(layout: Layout, data: bytes) -> None:
    book = load_workbook(BytesIO(data), keep_links=False)
    try:
        count = 0
        for sheet in book.worksheets:
            layout.headings.clear()
            width = sheet.max_column
            count += width * sheet.max_row
            if count > MAX_CELLS or width > MAX_COLUMNS:
                raise ValueError("oversized workbook")
            if any(c.data_type == "f" for row in sheet.iter_rows() for c in row):
                layout.warnings.append(f"unverified_formula:{sheet.title}")
                _isolated_prose(layout, sheet, width)
                continue
            values = [[_display(c) for c in row] for row in sheet.iter_rows()]
            groups, labels = set(), set()
            expanded = 0
            for area in sheet.merged_cells.ranges:
                first, top, last, bottom = area.bounds
                value = values[top - 1][first - 1]
                expanded += len(value) * (last - first + 1) * (bottom - top + 1)
                if expanded > MAX_CHARS:
                    raise ValueError("oversized merged text")
                if first == 1 and last == width:
                    labels.add(top)
                    continue
                if last > first:
                    groups.add(top)
                for i in range(top - 1, bottom):
                    for j in range(first - 1, last):
                        values[i][j] = value
            records = [
                (Locator(sheet_name=sheet.title, row=i, cell_range=f"A{i}:{get_column_letter(width)}{i}"), tuple(row))
                for i, row in enumerate(values, 1)
            ]
            _records(layout, records, labels=labels, grouped=groups)
    finally:
        book.close()


def parse_office(layout: Layout, data: bytes, kind: str) -> None:
    if kind == "pptx":
        for i, slide in enumerate(Presentation(BytesIO(data)).slides, 1):
            layout.headings.clear()
            _slide(layout, slide.shapes, Locator(slide_number=i))
    else:
        {"docx": _word, "xlsx": _excel, "csv": _csv}[kind](layout, data)
