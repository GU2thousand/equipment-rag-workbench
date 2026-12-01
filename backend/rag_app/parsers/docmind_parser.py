from html import escape


def layout_text(layout):
    text = layout.get("markdownContent") or layout.get("html") or layout.get("llmResult")
    if text:
        return text
    if layout.get("type") == "table" and layout.get("cells"):
        table = {}
        for cell in layout["cells"]:
            if "ysc" not in cell or "xsc" not in cell:
                continue
            entries = cell.get("layouts") or []
            value = cell.get("text") or " ".join(
                str(item.get("text") or item.get("markdownContent") or "") for item in entries
            )
            table.setdefault(cell["ysc"], {})[cell["xsc"]] = value
        if table:
            width = max(column for row in table.values() for column in row) + 1
            rows = (
                "<tr>" + "".join(f"<td>{escape(str(row.get(column, '')))}</td>"
                                 for column in range(width)) + "</tr>"
                for _, row in sorted(table.items())
            )
            return "<table>" + "".join(rows) + "</table>"
    return layout.get("text") or ""


def normalize_layouts(layouts, doc_id, extension, sha256):
    blocks = []
    for index, layout in enumerate(layouts):
        locator = {"kind": extension, "layout_index": layout.get("index", index)}
        if extension == "pdf":
            page = layout.get("pageNum")
            if isinstance(page, int) and page >= 0:
                locator["page_number"] = page + 1
            locator["block_index"] = locator.pop("layout_index")
            locator["precision"] = "block"
        blocks.append({
            "block_id": f"{doc_id}-layout-{index:04}",
            "doc_id": doc_id,
            "kind": layout.get("type") or "text",
            "text": layout_text(layout),
            "locator": locator,
            "source_sha256": sha256,
            "raw_ref": {"file": "docmind/layouts.json", "index": index},
        })
    return blocks
