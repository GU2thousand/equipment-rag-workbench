import csv
import re
from html import escape
from io import BytesIO, StringIO
from typing import NamedTuple
from zipfile import ZipFile, ZipInfo

from docx import Document as Word
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from .corpus_programs import Terms

HEADERS = ("项目", "受理条件", "办理时限（工作日）", "申请材料")


class Guide(NamedTuple):
    title: str
    imprint: str
    terms: Terms
    instructions: tuple[str, ...]

    @property
    def rows(self):
        t = self.terms
        return (
            ("首次申请", t.condition, str(t.days), t.material),
            (
                "信息变更",
                "原登记仍有效",
                str(max(1, t.days - 2)),
                f"更正后的{t.material}",
            ),
            (
                "补交材料",
                f"收到通知后{t.days + 3}日内",
                str(t.days + 1),
                f"{t.material}补充件",
            ),
            ("撤回申请", "尚未进入复核", "1", "申请撤回声明"),
        )

    @property
    def note(self):
        return f"注：{self.terms.exclusion}不予受理。"


def _office(package) -> bytes:
    source, canonical = BytesIO(), BytesIO()
    package.save(source)
    with ZipFile(source) as original, ZipFile(canonical, "w") as output:
        for name in sorted(original.namelist()):
            data = original.read(name)
            if name == "docProps/core.xml":
                data = re.sub(
                    rb"\d{4}-\d\d-\d\dT[\d:.]+Z", b"2026-10-01T00:00:00Z", data
                )
            info = ZipInfo(name, date_time=(2026, 10, 1, 0, 0, 0))
            info.create_system = 3
            output.writestr(info, data)
    return canonical.getvalue()


def _word(guide: Guide) -> bytes:
    file = Word()
    file.core_properties.author = "CivicKB"
    file.add_heading(guide.title, level=1)
    file.add_paragraph(guide.imprint)
    table = file.add_table(rows=0, cols=4)
    table.style = "Table Grid"
    for row in (HEADERS, *guide.rows):
        for cell, text in zip(table.add_row().cells, row, strict=True):
            cell.text = text
    file.add_paragraph(guide.note)
    for line in guide.instructions:
        file.add_paragraph(line)
    return _office(file)


def _sheet(guide: Guide) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "受理清单"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="155451")
    for row in guide.rows:
        sheet.append(row)
    for col, size in zip("ABCD", (16, 34, 24, 38), strict=True):
        sheet.column_dimensions[col].width = size
    sheet.freeze_panes = "A2"
    for line in (guide.note, guide.title, guide.imprint, *guide.instructions):
        sheet.append((line,))
        n = sheet.max_row
        sheet.merge_cells(start_row=n, end_row=n, start_column=1, end_column=4)
    return _office(book)


def _slides(guide: Guide) -> bytes:
    deck = Presentation()
    deck.core_properties.author = "CivicKB"
    deck.slide_width = Inches(13)
    deck.slide_height = Inches(7.5)

    def line(slide, y, text, size=18):
        p = slide.shapes.add_textbox(
            Inches(0.6), Inches(y), Inches(12), Inches(0.6)
        ).text_frame.paragraphs[0]
        p.text = text
        p.font.size = Pt(size)
        p.font.color.rgb = RGBColor.from_string("164544")

    cover = deck.slides.add_slide(deck.slide_layouts[6])
    line(cover, 0.6, guide.title, 30)
    line(cover, 1.45, guide.imprint, 15)
    for i, text in enumerate(guide.instructions):
        line(cover, 2.5 + i * 0.95, text)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    line(slide, 0.45, "表1  申请与变更", 26)
    table = slide.shapes.add_table(
        5, 4, Inches(0.65), Inches(1.4), Inches(11.7), Inches(4)
    ).table
    for column, width in zip(table.columns, (1.7, 3.5, 2.5, 4), strict=True):
        column.width = Inches(width)
    for i, row in enumerate((HEADERS, *guide.rows)):
        for j, value in enumerate(row):
            cell = table.cell(i, j)
            cell.text = value
            cell.text_frame.paragraphs[0].font.size = Pt(14)
    line(slide, 5.8, guide.note)
    line(slide, 6.6, guide.imprint, 13)
    return _office(deck)


def _pdf(guide: Guide) -> bytes:
    data = BytesIO()
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    page = Canvas(data, pagesize=(595, 420), invariant=True, pageCompression=0)
    page.setAuthor("CivicKB")
    page.setTitle(guide.title)
    columns = (24, 105, 290, 393, 571)
    for n in (1, 2):
        page.setFillColorRGB(0.08, 0.25, 0.26)
        page.setFont("STSong-Light", 17)
        page.drawString(24, 386, guide.title)
        page.setFont("STSong-Light", 10)
        page.drawString(24, 361, guide.imprint)
        page.drawString(24, 331, "表1  申请与变更" + ("（续表）" if n == 2 else ""))
        page.setStrokeColorRGB(0.14, 0.34, 0.37)
        page.grid(columns, [315, 276, 237, 198])
        headers = HEADERS if n == 1 else ("项目", "受理条件", "办理时限", "申请材料")
        rows = guide.rows[:2] if n == 1 else guide.rows[2:]
        for i, row in enumerate((headers, *rows)):
            for x, text in zip(columns[:-1], row, strict=True):
                page.drawString(x + 6, 292 - 39 * i, text)
        if n == 1:
            for i, text in enumerate(guide.instructions):
                page.drawString(24, 165 - 24 * i, text)
        else:
            page.drawString(24, 170, guide.note)
            page.drawString(
                24, 144, "补交材料时应注明原受理编号。逾期未补交的，按撤回处理。"
            )
        page.drawRightString(571, 26, f"第{n}页  共2页")
        page.showPage()
    page.save()
    return data.getvalue()


def _csv(guide: Guide) -> bytes:
    data = StringIO()
    writer = csv.writer(data, lineterminator="\n")
    writer.writerows((HEADERS, *guide.rows))
    for text in (guide.note, guide.title, guide.imprint, *guide.instructions):
        writer.writerow((text, "", "", ""))
    return data.getvalue().encode()


def _html(guide: Guide) -> bytes:
    def tr(row, tag):
        return "<tr>" + "".join(f"<{tag}>{escape(v)}</{tag}>" for v in row) + "</tr>"

    rows = "".join(tr(row, "td") for row in guide.rows)
    notes = "".join(f"<p>{escape(s)}</p>" for s in (guide.note, *guide.instructions))
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        f"<title>{escape(guide.title)}</title><body><h1>{escape(guide.title)}</h1>"
        f"<p>{escape(guide.imprint)}</p><table><caption>表1 申请与变更</caption>"
        f"<thead>{tr(HEADERS, 'th')}</thead><tbody>{rows}</tbody></table>{notes}</body></html>"
    ).encode()


RENDER = {
    "pdf": _pdf,
    "pptx": _slides,
    "docx": _word,
    "xlsx": _sheet,
    "csv": _csv,
    "html": _html,
}
