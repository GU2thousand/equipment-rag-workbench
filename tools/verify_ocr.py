"""Measure macOS Vision against generated text. No source files or answer sets are read."""

import json
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from rag_app.core.local_ocr import AppleVisionOCR
from rag_app.core.models import Document
from rag_app.core.parsing import parse_document
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def _render(lines: tuple[str, ...]) -> Image.Image:
    image = Image.new("RGB", (1600, 380), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/System/Library/Fonts/STHeiti Medium.ttc", 80)
    for i, line in enumerate(lines):
        draw.text((60, 55 + 125 * i), line, font=font, fill="black")
    return image


def _image(lines: tuple[str, ...], fmt: str, *, degraded: bool = False) -> bytes:
    image = _render(lines)
    if degraded:
        image = image.resize((96, 23)).resize(image.size)
    output = BytesIO()
    image.save(output, fmt, quality=10 if degraded else 90)
    return output.getvalue()


def _pdf(native: str, scan: tuple[str, ...], mixed: tuple[str, ...]) -> bytes:
    output = BytesIO()
    pdf = Canvas(output, pagesize=(800, 260), invariant=True)
    pdf.drawString(30, 150, native)
    pdf.showPage()
    pdf.drawImage(ImageReader(_render(scan)), 0, 0, width=800, height=190)
    pdf.showPage()
    pdf.drawImage(ImageReader(_render(mixed[:1])), 0, 70, width=800, height=190)
    pdf.setFont("Helvetica", 36)
    pdf.drawString(30, 40, mixed[1])
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def measure() -> dict:
    provider = AppleVisionOCR()
    png = ("城市图书馆开放时间", "预约编号38527")
    jpeg = ("社区服务中心", "收件编号90236")
    scan = ("申请材料清单", "办理时限12个工作日")
    mixed = ("服务窗口编号2679", "FILE 4732")
    native = "NATIVE 6814"
    degraded = ("维修补贴标准", "核定金额8264元")
    samples = [
        ("clean.png", _image(png, "PNG"), [(None, png)]),
        ("clean.jpg", _image(jpeg, "JPEG"), [(None, jpeg)]),
        ("pages.pdf", _pdf(native, scan, mixed), [(1, (native,)), (2, scan), (3, mixed)]),
        ("degraded.jpg", _image(degraded, "JPEG", degraded=True), [(None, degraded)]),
    ]
    observations = []
    for name, data, pages in samples:
        doc = Document(
            document_id=name,
            document_family_id=name,
            document_number="synthetic",
            document_version="1",
            title="合成识别自测",
            filename=name,
            source_hash=sha256(data).hexdigest(),
        )
        parsed = parse_document(doc, data, provider=provider, retries=0)
        for page, expected in pages:
            blocks = [b for b in parsed.blocks if b.locator.page_number == page]
            lines = [line.strip() for block in blocks for line in block.original_text.splitlines()]
            observed = lines.copy()
            missed = []
            for line in expected:
                if line in observed:
                    observed.remove(line)
                else:
                    missed.append(line)
            observations.append(
                {
                    "sample": name,
                    "page": page,
                    "target": "native" if page == 1 else "ocr",
                    "expected": expected,
                    "actual": lines,
                    "missed": missed,
                    "extra": observed,
                    "exact": len(expected) - len(missed),
                    "kinds": [b.kind for b in blocks],
                    "confidence": [b.confidence for b in blocks],
                    "needs_review": parsed.needs_review,
                    "warnings": parsed.warnings,
                }
            )
    ocr = [item for item in observations if item["target"] == "ocr"]
    return {
        "provider": provider.name,
        "version": provider.version,
        "ocr_lines": sum(len(item["expected"]) for item in ocr),
        "exact_ocr_lines": sum(item["exact"] for item in ocr),
        "samples": observations,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=False, indent=2))
