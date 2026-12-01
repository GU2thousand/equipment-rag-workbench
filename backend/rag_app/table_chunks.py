import hashlib
import json
import re

from bs4 import BeautifulSoup

from .indexing import chunk_blocks


def markdown_rows(text):
    rows = []
    for match in re.finditer(r"^\s*(\|[^\n]+\|)[ \t]*$", text, re.M):
        line = match[1]
        cells = re.split(r"(?<!\\)\|", line[1:-1])
        rows.append((line, cells, list(match.span(1))))
    if not rows or len(rows) != len(text.strip().splitlines()):
        return None
    header = []
    if len(rows) > 1 and all(re.fullmatch(r":?-{2,}:?", cell.strip()) for cell in rows[1][1]):
        header, rows = rows[:2], rows[2:]
    return header, rows


def html_rows(text):
    tree = BeautifulSoup(text, "html.parser")
    table = tree.find("table")
    if table is None or len(tree.find_all("table")) != 1:
        return None
    nodes = table.find_all("tr")
    spans = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", text, flags=re.S | re.I))
    if len(nodes) != len(spans):
        return None
    header, rows = [], []
    for node, span in zip(nodes, spans, strict=True):
        cells = node.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        try:
            columns = [cell.get_text(" ", strip=True) for cell in cells
                       for _ in range(int(cell.get("colspan", "1")))]
        except ValueError:
            return None
        item = (span[0], columns, list(span.span()))
        if not rows and (node.find_parent("thead") is not None or all(cell.name == "th" for cell in cells)):
            header.append(item)
        else:
            rows.append(item)
    return header, rows


def make_chunk(block, row, header, continued_from, html):
    line, _, offsets = row
    parts = [item[0] for item in header] + [line]
    text = "<table>" + "\n".join(parts) + "</table>" if html else "\n".join(parts)
    key = json.dumps([block["doc_id"], block["block_id"], offsets, "table_rows"])
    return {
        "chunk_id": hashlib.sha256(key.encode()).hexdigest(), "doc_id": block["doc_id"],
        "block_id": block["block_id"], "char_range": offsets, "locator": block["locator"],
        "text": text, "metadata": {"table_header": bool(header), "continued_from": continued_from},
    }


def table_row_chunks(blocks):
    chunks = []
    prior_table = None
    for block in blocks:
        text = block["text"]
        if block["kind"] != "table":
            chunks.extend(chunk_blocks([block]))
            continue
        html = bool(re.match(r"\s*<table\b", text, re.I))
        parsed = html_rows(text) if html else markdown_rows(text)
        if not parsed or not parsed[1]:
            chunks.extend(chunk_blocks([block]))
            prior_table = None
            continue
        header, rows = parsed
        widths = {len(row[1]) for row in rows}
        if len(widths) != 1:
            chunks.extend(chunk_blocks([block]))
            prior_table = None
            continue
        width = widths.pop()
        page = block["locator"].get("page_number")
        continued_from = None
        if not header and prior_table and isinstance(page, int):
            previous, previous_header, previous_width, previous_html = prior_table
            previous_page = previous["locator"].get("page_number")
            if (previous["doc_id"] == block["doc_id"] and previous_page == page - 1
                    and width == previous_width and html == previous_html):
                header = previous_header
                if header:
                    continued_from = previous["block_id"]
        chunks.extend(make_chunk(block, row, header, continued_from, html) for row in rows)
        prior_table = (block, header, width, html)
    return chunks
