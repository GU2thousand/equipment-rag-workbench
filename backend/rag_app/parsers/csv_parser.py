import csv
import re
from pathlib import Path


def parse_csv(source: Path, doc_id: str, filename: str, sha256: str) -> list[dict]:
    course_id = re.match(r"^(D\d{2})-", filename)
    prefix = course_id.group(1) if course_id else doc_id
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if not header or any(not field.strip() for field in header) or len(set(header)) != len(header):
            raise ValueError("CSV 表头为空或有重复列名")
        blocks = []
        for number, row in enumerate((row for row in reader if row), 1):
            if len(row) != len(header):
                raise ValueError(f"CSV 第 {number} 条记录的列数与表头不一致")
            blocks.append({
                "block_id": f"{prefix}-r{number:03}",
                "doc_id": doc_id,
                "kind": "table_row",
                "text": "; ".join(f"{key}: {value}" for key, value in zip(header, row, strict=True)),
                "locator": {"kind": "csv", "row": number, "header": True},
                "source_sha256": sha256,
                "raw_ref": {"file": "source.csv", "row": number},
            })
    return blocks
