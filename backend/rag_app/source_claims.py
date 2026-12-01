"""Validate numeric lines against their cited excerpt in a requested figure."""

import re
from collections import Counter
from decimal import Decimal
from unicodedata import normalize

MARKER = re.compile(r"\[(c\d+)\]")
NUMBER = re.compile(r"(?<![A-Za-z0-9])[+\-−]?\d+(?:\.\d+)?")
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,8}-[0-9]+")
FIGURE = re.compile(r"图\s*(\d+\s*[-－–]\s*[A-Za-z0-9]+)", re.I)

INSTRUCTIONS = """
逐条引用校验已开启。answer 每行只写一条结论，各行末尾注明对应引用。
金额每项单独一行；图上的坐标每个点单独一行。数值行用完整单位，行内不要写图号或文档编号。
额外给出 numeric_claims 数组。每条数值行必须有一个对象：line（去掉[c编号]后的原句），
citation_id（该行引用的指定来源），quote（从这个片段逐字复制的单段原文，含该行所有数值）。
图表的原文数值和单位可以在同一段多行原文中。答案应覆盖问题要求的各项数值。
背景说明可以引用补充片段。找不到指定图的可靠证据时拒答，不得用其他图里的数值替代。
"""


def normalized(value):
    return normalize("NFKC", value).replace("−", "-").replace("–", "-")


def numbers(value):
    text = FIGURE.sub("", IDENTIFIER.sub("", normalized(value)))
    return Counter(Decimal(token) for token in NUMBER.findall(text))


def figure_ids(value):
    return {re.sub(r"\s+", "", normalized(match)).casefold() for match in FIGURE.findall(value)}


def validate_numeric_lines(raw, question, result):
    """Return a safe reason code when any numeric line lacks figure provenance."""
    lines = {}
    for line in result["answer"].splitlines():
        plain = MARKER.sub("", line).strip().rstrip("。；;！!").rstrip()
        if numbers(plain):
            if plain in lines:
                return "duplicate_numeric_line"
            lines[plain] = set(MARKER.findall(line))
    entries = raw.get("numeric_claims")
    if not lines or not isinstance(entries, list) or len(entries) != len(lines):
        return "numeric_line_coverage"
    sources = {item["citation_id"]: item for item in result["citations"]}
    figures = figure_ids(question)
    seen = set()
    for item in entries:
        if not isinstance(item, dict):
            return "invalid_claim"
        line, cid, quote = (item.get(key) for key in ("line", "citation_id", "quote"))
        if not all(isinstance(value, str) for value in (line, cid, quote)):
            return "invalid_claim"
        line = line.strip().rstrip("。；;！!").rstrip()
        source = sources.get(cid)
        if line in seen or cid not in lines.get(line, set()) or not source or not source.get("requested_source"):
            return "numeric_line_wrong_source"
        if figures and not figures.issubset(figure_ids(source["text"])):
            return "figure_not_identified"
        if not quote.strip() or quote not in source["text"] or numbers(line) - numbers(quote):
            return "numeric_excerpt_mismatch"
        seen.add(line)
    return None
