import json
from pathlib import Path

from rag_app.indexing import chunk_blocks
from rag_app.table_chunks import table_row_chunks


def table(text, ident="a", page=1, kind="table"):
    return {"doc_id": "doc", "block_id": ident, "kind": kind, "text": text,
            "locator": {"kind": "pdf", "page_number": page}}


def test_rows_repeat_header():
    chunks = table_row_chunks([table("|名称|时长|\n|---|---|\n|a|1|\n|b|2|\n|c|3|")])
    assert len(chunks) == 3
    assert all(c["text"].startswith("|名称|时长|") and c["metadata"]["table_header"] for c in chunks)


def test_continuation_reuses_prior_header():
    chunks = table_row_chunks([
        table("|名称|时长|\n|---|---|\n|a|1|"),
        table("|b|2|\n|c|3|", ident="b", page=2),
    ])
    assert chunks[1]["metadata"] == {"table_header": True, "continued_from": "a"}
    assert chunks[1]["text"].startswith("|名称|时长|")


def test_plain_blocks_are_unchanged():
    blocks = [table("plain text" * 100, kind="text")]
    assert table_row_chunks(blocks) == chunk_blocks(blocks)


def test_d02_page16_row_bundles_header():
    path = Path(__file__).with_name("fixtures") / "d02-page16-table.json"
    block = json.loads(path.read_text())
    target = "| 500|"
    assert target in block["text"]
    assert not any(target in c["text"] and "累计小时" in c["text"]
                   for c in chunk_blocks([block], window=110, overlap=10))
    assert any(target in c["text"] and "累计小时" in c["text"] for c in table_row_chunks([block]))


def test_real_long_table_loses_header_at_baseline_window():
    path = Path(__file__).with_name("fixtures") / "d22-long-table.json"
    block = json.loads(path.read_text())
    rows = table_row_chunks([block])
    assert len(block["text"]) > 600 and len(rows) > 1
    assert all(c["metadata"]["table_header"] for c in rows)
    late = rows[-1]
    header = late["text"].splitlines()[0]
    row = late["text"].splitlines()[-1]
    assert not any(header in chunk["text"] and row in chunk["text"] for chunk in chunk_blocks([block]))
