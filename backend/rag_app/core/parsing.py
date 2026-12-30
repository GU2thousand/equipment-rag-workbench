"""Offline native parsing. OCR runs only through an explicitly supplied provider."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, Protocol

import pdfplumber
from lxml import html
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from .models import Block, Document, Locator, Parsed
from .tables import FOOTNOTE, MAX_CELLS, MAX_CHARS, Layout, continues_note, expand

PARSER_VERSION = "native-v5"
MAX_BYTES = 16 * 1024 * 1024
MIN_CONFIDENCE = 0.8


class Recognition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    text: str = Field(min_length=1, max_length=100_000)
    confidence: float = Field(ge=0, le=1)
    kind: Literal["ocr", "chart", "text"] = "ocr"


class VisionProvider(Protocol):
    name: str
    version: str

    def recognize(self, data: bytes, *, media_type: str, page_number: int | None) -> Recognition:
        """Read an image or a specified one-based page of the original PDF bytes."""
        ...


@dataclass(frozen=True)
class ReviewItem:
    document_id: str
    source_hash: str
    locator: Locator
    reason: str
    confidence: float | None = None


def review_queue(parsed: Iterable[Parsed]) -> tuple[ReviewItem, ...]:
    queue = []
    for item in parsed:
        for warning in item.warnings:
            reason, _, location = warning.partition(":")
            if reason == "unverified_formula":
                at = Locator(sheet_name=location)
            else:
                at = Locator(page_number=int(location) if location.isdecimal() else None)
            block = next((b for b in item.blocks if b.locator.page_number == at.page_number
                          and b.confidence is not None and b.confidence < MIN_CONFIDENCE), None)
            queue.append(ReviewItem(
                item.document.document_id, item.document.source_hash, block.locator if block else at,
                reason, block.confidence if block else None,
            ))
    return tuple(queue)


def _recognize(layout: Layout, provider: VisionProvider | None, data: bytes,
               media_type: str, retries: int, page: int | None = None) -> None:
    suffix = f":{page}" if page else ""
    if provider is None:
        layout.warnings.append("ocr_unavailable" + suffix)
        return
    for attempt in range(retries + 1):
        try:
            result = provider.recognize(data, media_type=media_type, page_number=page)
            if not isinstance(result, Recognition) or not result.text.strip():
                raise ValueError("missing recognition")
        except (TimeoutError, OSError, RuntimeError, ValueError, TypeError):
            if attempt == retries:
                layout.warnings.append("ocr_failed" + suffix)
            continue
        if result.confidence < MIN_CONFIDENCE:
            layout.warnings.append("low_confidence" + suffix)
        layout.text(result.text, Locator(page_number=page), kind=result.kind, confidence=result.confidence)
        return


def _pdf_grid(layout: Layout, table, at: Locator, page_width: float) -> None:
    xs = sorted({edge for x0, _, x1, _ in table.cells for edge in (x0, x1)})
    ys = sorted({edge for _, y0, _, y1 in table.cells for edge in (y0, y1)})
    if len(xs) * len(ys) > MAX_CELLS:
        raise ValueError("oversized PDF grid")
    rows = []
    for row, values in zip(table.rows, table.extract(), strict=True):
        spans = []
        for rect, value in zip(row.cells, values, strict=True):
            if rect is not None:
                x0, y0, x1, y1 = rect
                spans.append(((value or "").strip(), ys.index(y1) - ys.index(y0), xs.index(x1) - xs.index(x0)))
        rows.append(spans)
    grid, depth = expand(rows)
    layout.table(grid, at, positions=tuple(x / page_width for x in xs), depth=depth)


def _wrapped_line(line: dict, following) -> bool:
    height = line["bottom"] - line["top"]
    return (isinstance(following, dict) and following["top"] - line["bottom"] <= height
            and abs(following["x0"] - line["x0"]) <= 4 * height
            and continues_note(line["text"], following["text"]))


def _pdf(layout: Layout, data: bytes, provider: VisionProvider | None, retries: int) -> bool:
    scanned = False
    with pdfplumber.open(BytesIO(data)) as pdf:
        if len(pdf.pages) > 256:
            raise ValueError("too many PDF pages")
        for page in pdf.pages:
            at = Locator(page_number=page.page_number)
            if len(page.chars) > 100_000 or len(page.edges) > 4_000:
                raise ValueError("oversized PDF page")
            native = "".join(c["text"] for c in page.chars).strip()
            scan = any(i["width"] * i["height"] > 0.5 * page.width * page.height for i in page.images)
            if not native or (scan and len(native) < 40) or native.count("(cid:") * 10 > len(native):
                scanned = True
                _recognize(layout, provider, data, "application/pdf", retries, page.page_number)
                continue
            tables = page.find_tables()
            flow = [(t.bbox[1], t) for t in tables]
            for line in page.extract_text_lines(return_chars=False):
                x = (line["x0"] + line["x1"]) / 2
                y = (line["top"] + line["bottom"]) / 2
                if not any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in (t.bbox for t in tables)):
                    flow.append((line["top"], line))
            flow.sort(key=lambda entry: entry[0])
            i = 0
            while i < len(flow):
                _, part = flow[i]
                i += 1
                if not isinstance(part, dict):
                    _pdf_grid(layout, part, at, page.width)
                    continue
                lines = [part["text"]]
                if FOOTNOTE.match(lines[0]):
                    while i < len(flow) and _wrapped_line(part, flow[i][1]):
                        _, part = flow[i]
                        lines.append(part["text"])
                        i += 1
                layout.text("\n".join(lines), at)
            page.close()
    return scanned


_INLINE = html.defs.phrase_tags | html.defs.font_style_tags | {
    "a", "bdi", "bdo", "br", "font", "img", "mark", "q", "span", "sub", "sup", "time", "wbr",
}


def _table_tail(table) -> str:
    parts = [table.tail or ""]
    for sibling in table.itersiblings():
        if isinstance(sibling.tag, str):
            if sibling.tag not in _INLINE:
                break
            parts.append(sibling.text_content())
        parts.append(sibling.tail or "")
    return "".join(parts).strip()


def _html(layout: Layout, data: bytes) -> None:
    root = html.document_fromstring(data, parser=html.HTMLParser(encoding="utf-8", no_network=True))
    for node in root.xpath("//script|//style|//template|//noscript|//head|//*[@hidden]"):
        node.drop_tree()
    for node in root.xpath("//br"):
        node.tail = "\n" + (node.tail or "")
    tags = {"p", "pre", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "figcaption", "div"}
    for i, node in enumerate(root.iter()):
        if node.tag not in tags or node.xpath("ancestor::table"):
            continue
        at = Locator(paragraph_index=i)
        if node.tag == "table":
            rows = []
            depth = 0
            for tr in node.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
                cells = tr.xpath("./th|./td")
                if cells and (tr.getparent().tag == "thead" or all(c.tag == "th" for c in cells)):
                    depth += 1
                rows.append([(c.text_content().strip(), int(c.get("rowspan", "1")), int(c.get("colspan", "1")))
                             for c in cells])
            grid, inferred = expand(rows)
            layout.table(grid, at, title=node.xpath("string(./caption)").strip(), depth=depth or inferred)
            layout.text(_table_tail(node), at)
        elif not any(child.tag in tags for child in node.iterdescendants()):
            layout.text(node.text_content().strip(), at, level=int(node.tag[1]) if node.tag.startswith("h") else None)
    if not layout.blocks:
        layout.text(root.text_content().strip(), Locator())


def _lines(layout: Layout, text: str, markdown: bool) -> None:
    lines = text.splitlines()
    i = 0
    fence = ""
    while i < len(lines):
        line = lines[i]
        value = line.strip()
        at = Locator(paragraph_index=i)
        i += 1
        if markdown and (marker := re.match(r"^(~{3,}|`{3,})", value)):
            fence = "" if fence and marker[1].startswith(fence) else marker[1]
            continue
        if markdown and not fence:
            if heading := re.fullmatch(r"(#{1,6})\s+(.+)", value):
                layout.text(heading[2], at, level=len(heading[1]))
                continue
            if "|" in value and i < len(lines) and re.fullmatch(r"[\s|:-]+", lines[i]) and "-" in lines[i]:
                indexes = [i - 1]
                i += 1
                while i < len(lines) and "|" in lines[i]:
                    indexes.append(i)
                    i += 1
                grid = [tuple(s.strip() for s in re.split(r"(?<!\\)\|", lines[j].strip().strip("|")))
                        for j in indexes]
                layout.table(grid, at, locations=[Locator(paragraph_index=j) for j in indexes])
                continue
        layout.text(line, at, kind="code" if fence else "text")


class _Content(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    checksum: str = ""
    blocks: tuple[Block, ...]
    provider: str

    def digest(self, key: str) -> str:
        body = self.model_dump_json(exclude={"checksum"})
        return sha256((key + body).encode()).hexdigest()


def _format(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower().lstrip(".")
    ext = {"jpg": "jpeg", "markdown": "md", "htm": "html"}.get(ext, ext)
    if data.startswith(b"%PDF-"):
        kind = "pdf"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        kind = "jpeg"
    elif data.startswith(b"PK\x03\x04"):
        from .office import office_format
        kind = office_format(data)
    else:
        if b"\0" in data or len(data) > MAX_CHARS * 3:
            raise ValueError("invalid text input")
        data.decode("utf-8-sig")
        if ext:
            kind = ext if ext in ("csv", "txt", "md", "html") else ""
        elif re.match(rb"\s*<(?:!doctype html|html|body|h1|table|p)\b", data, re.IGNORECASE):
            kind = "html"
        else:
            kind = "md" if data.startswith(b"# ") else "txt"
    if not kind or (ext and ext != kind):
        raise ValueError("unsupported or mismatched source type")
    return kind


def _native(data: bytes, kind: str, provider: VisionProvider | None, retries: int):
    layout = Layout()
    used = False
    if kind == "pdf":
        used = _pdf(layout, data, provider, retries)
    elif kind in {"png", "jpeg"}:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 24_000_000 or image.format.lower() != kind:
                raise ValueError("invalid image")
            image.verify()
        used = True
        _recognize(layout, provider, data, "image/" + kind, retries)
    elif kind == "html":
        _html(layout, data)
    elif kind in ("md", "txt"):
        _lines(layout, data.decode("utf-8-sig"), kind == "md")
    else:
        from .office import parse_office
        parse_office(layout, data, kind)
    if not layout.blocks and not layout.warnings:
        layout.warnings.append("empty_content")
    return layout.finish(), tuple(layout.warnings), used


def parse_document(document: Document, data: bytes, *, cache_dir: Path | None = None,
                   provider: VisionProvider | None = None, retries: int = 1) -> Parsed:
    if not data or len(data) > MAX_BYTES or not 0 <= retries <= 4:
        raise ValueError("invalid source size or retry count")
    if sha256(data).hexdigest() != document.source_hash:
        raise ValueError("source hash mismatch")
    kind = _format(document.filename, data)
    engine = "native"
    if provider is not None:
        if not all(re.fullmatch(r"[\w.-]{1,64}", v) for v in (provider.name, provider.version)):
            raise ValueError("invalid provider identity")
        engine = f"{provider.name}:{provider.version}"
    key = sha256(f"{PARSER_VERSION}:{document.source_hash}:{kind}:{engine}".encode()).hexdigest()
    cache = cache_dir / f"{key}.json" if cache_dir else None
    if cache and cache.is_file() and not cache.is_symlink() and cache.stat().st_size <= 2 * MAX_BYTES:
        try:
            content = _Content.model_validate_json(cache.read_bytes())
            if content.blocks and content.checksum == content.digest(key):
                return Parsed(document=document, parser_version=PARSER_VERSION,
                              blocks=content.blocks, provider=content.provider)
        except (OSError, ValueError):
            pass
    try:
        blocks, warnings, used = _native(data, kind, provider, retries)
    except Exception as exc:
        raise ValueError("could not parse source") from exc
    blocked = not blocks or any(not w.startswith("unverified_formula:") for w in warnings)
    version = PARSER_VERSION
    if kind == "xlsx" and warnings:
        formula_sheets = {w.partition(":")[2] for w in warnings if w.startswith("unverified_formula:")}
        if any(b.locator.sheet_name in formula_sheets for b in blocks):
            version += "-xlsx-prose-v1"
    result = Parsed(document=document, blocks=blocks, parser_version=version,
                    provider=engine if used else "native", warnings=warnings, needs_review=blocked)
    if cache and not warnings:
        content = _Content(blocks=blocks, provider=result.provider)
        content = content.model_copy(update={"checksum": content.digest(key)})
        cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=cache.parent, delete=False) as temp:
            temp.write(content.model_dump_json().encode())
        Path(temp.name).replace(cache)
    return result
