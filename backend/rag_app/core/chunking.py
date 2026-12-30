"""Produce search-only enrichments separately from quotable physical text."""

import json
import re
from collections.abc import Iterator
from hashlib import sha256

from ..indexing import chunk_blocks
from .models import Block, Chunk, Document, Parsed
from .tables import normalize, unit

_BOUNDARY = re.compile(r"[。！？；\n]|[.!?;](?=\s|$)")
_TOPICS = re.compile(r"适用[对象范围]+|受理条件|办理时限|申请材料|办理流程|申请条件|有效期|"
                     r"例外|补贴|费用|操作步骤|安全|保养|维护|功率|容量|电压|温度|重量")


def _id(*parts) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _windows(parsed: Parsed, namespace: str) -> Iterator[Chunk]:
    for block in parsed.blocks:
        raw = {"doc_id": namespace, "block_id": block.block_id, "text": block.original_text,
               "locator": block.locator}
        for part in chunk_blocks([raw]):
            text = part["text"]
            physical = block.locator.model_copy(update={"page_range": None})
            yield Chunk(chunk_id=part["chunk_id"], block_id=block.block_id, document=parsed.document,
                        text=text, original_text=text, normalized_text=normalize(text), locator=physical,
                        search_text=text, char_range=tuple(part["char_range"]))


def _search(document: Document, block: Block, text: str, strategy: str) -> str:
    if strategy in {"row", "parent"}:
        return text
    values = (document.title, document.document_number, document.document_version, document.region,
              document.service_item, document.applicable_object, *document.aliases, *block.heading_path,
              block.locator.sheet_name, block.table_title)
    metadata = " ".join(dict.fromkeys(value for value in values if value))
    parts = [metadata, text]
    if strategy in {"summary", "questions"}:
        subject = document.service_item or document.title
        labels = block.headers or tuple(dict.fromkeys(_TOPICS.findall(text)))
        topics = "、".join(labels) or "适用规定"
        if strategy == "summary":
            parts.append(f"{subject}的{topics}。" + ("另附例外说明。" if block.footnotes else ""))
        else:
            parts.extend(f"{subject}的{label}有哪些规定？" for label in labels or (topics,))
    return "\n".join(parts)


def _fragments(block: Block, limit: int) -> Iterator[tuple[Block, int, int]]:
    value = block.original_text
    start = 0
    while start < len(value):
        end = len(value) if block.locator.table_id else min(start + limit, len(value))
        if end < len(value):
            bounds = _BOUNDARY.finditer(value, start, end)
            end = max((match.end() for match in bounds), default=end)
        yield block, start, end
        start = end


def _sections(blocks: tuple[Block, ...]) -> list[list[Block]]:
    groups = {}
    run = 0
    prior = None
    for block in blocks:
        at = block.locator
        if block.kind in {"page_marker", "table_title"} or not block.original_text.strip():
            continue
        if block.kind == "table_header" and not (
            at.table_id and at.page_range and at.page_number == at.page_range[0] < at.page_range[1]
        ):
            continue
        if at.table_id:
            key = ("table", at.table_id)
            prior = None
        else:
            scope = (block.section_path, at.slide_number, at.sheet_name)
            if prior != scope:
                run += 1
                prior = scope
            key = ("text", run)
        groups.setdefault(key, []).append(block)
    return list(groups.values())


def _header_origins(group: list[Block]) -> list[Block]:
    first = group[0]
    span = first.locator.page_range
    if first.kind != "table_header" or not span:
        return []
    if not any(b.kind == "table_row" and b.locator.page_range == span
               and span[0] < (b.locator.page_number or 0) <= span[1]
               and b.headers == first.headers and b.units == first.units for b in group):
        return []
    origins = []
    for block in group:
        if block.kind != "table_header":
            break
        origins.append(block.model_copy(update={"cells": ()}))
    return origins


def _families(group: list[Block], parent_limit: int | None):
    headers = _header_origins(group) if parent_limit else []
    if group[0].locator.table_id:
        group = [block for block in group if block.kind != "table_header"]
        if not group:
            return
    if parent_limit is None:
        yield [piece for block in group for piece in _fragments(block, 600)], ""
        return
    first = group[0]
    if first.locator.table_id:
        labels = [b.original_text for b in headers] or [" | ".join(first.headers)]
        prefix = (first.table_title, *labels)
    else:
        prefix = first.section_path
    notes = [block for block in group if block.kind == "footnote"]
    lead = [line for line in prefix if line]
    tail = list(dict.fromkeys([*first.footnotes, *(b.original_text for b in notes)]))
    reserved = sum(len(line) + 1 for line in (*lead, *tail))
    remaining = parent_limit - reserved
    family = []
    lines = []
    origins = [(b, 0, len(b.original_text)) for b in (*headers, *notes)]
    limit = parent_limit - reserved if parent_limit > reserved else parent_limit
    for block in group:
        if block.kind == "footnote":
            continue
        if block.kind == "heading" and block.original_text in lead:
            family.append((block, 0, len(block.original_text)))
            continue
        for piece in _fragments(block, min(600, limit)):
            _, start, end = piece
            line = block.original_text[start:end]
            if family and len(line) > remaining:
                yield family + origins, "\n".join(lead + lines + tail)
                family, lines = [], []
                remaining = parent_limit - reserved
            family.append(piece)
            lines.append(line)
            remaining -= len(line) + 1
    if family or notes:
        yield family + origins, "\n".join(lead + lines + tail)


def _header_key(block: Block) -> tuple:
    at = block.locator
    return (at.table_id, at.page_number, at.page_range, at.slide_number, at.sheet_name,
            block.table_title, block.headers, block.units)


def row_labels(row: Block | Chunk) -> tuple[str, ...]:
    if row.locator.sheet_name:
        return tuple(label.rsplit(" / ", 1)[-1] for label in row.headers)
    return row.headers


def chunks(parsed: Parsed, strategy: str = "title", *, parent_limit: int = 1800) -> tuple[Chunk, ...]:
    if strategy not in {"window", "row", "parent", "title", "summary", "questions"} or parent_limit <= 0:
        raise ValueError("invalid strategy or parent budget")
    doc = parsed.document
    namespace = _id(doc.domain, doc.document_id, doc.document_version, doc.source_hash, parsed.parser_version,
                    parsed.provider, strategy)
    if strategy == "window":
        return tuple(_windows(parsed, namespace))

    physical_headers = {
        _header_key(b): b for b in parsed.blocks
        if b.kind == "table_header" and b.locator.table_id and b.original_text == " | ".join(b.cells)
    }
    results = []
    for group in _sections(parsed.blocks):
        for members, body in _families(group, None if strategy == "row" else parent_limit):
            first, offset, _ = members[0]
            parent = _id(namespace, first.block_id, offset, parent_limit) if strategy != "row" else None
            for block, start, stop in members:
                original = block.original_text[start:stop]
                text = searchable = original
                repeated_units = ()
                printed_header = None
                at = block.locator
                if block.cells:
                    text = searchable = "\n".join((" | ".join(block.headers), original, *block.footnotes))
                    header = physical_headers.get(_header_key(block))
                    if header and at.sheet_name:
                        if (header.locator.row and at.row and header.locator.row < at.row
                                and header.cells == row_labels(block)):
                            text = "\n".join((header.original_text, original, *block.footnotes))
                        else:
                            header = None
                    printed_header = header.original_text if header else ""
                    if header and at.page_range and at.page_number and at.page_number > at.page_range[0]:
                        repeated_units = tuple(map(unit, header.cells))
                results.append(Chunk(
                    document=doc, chunk_id=_id(namespace, parent, block.block_id, start, stop),
                    block_id=block.block_id, locator=block.locator, parent_id=parent,
                    parent_text=body if parent else "", char_range=(start, stop), text=text,
                    search_text=_search(doc, block, searchable, strategy), heading_path=block.heading_path,
                    section_path=block.section_path, footnotes=block.footnotes, headers=block.headers,
                    cells=block.cells, units=block.units, repeated_units=repeated_units,
                    printed_header=printed_header, table_title=block.table_title,
                    original_text=original, normalized_text=normalize(original),
                ))
    return tuple(results)
