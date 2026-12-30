"""Preserve physical rows while assigning logical tables within a single source."""

import re
import unicodedata
from dataclasses import dataclass, field

from .models import Block, Locator

MAX_CELLS = 100_000
MAX_COLUMNS = 256
MAX_CHARS = 2_000_000

_CAPTION = re.compile(
    r"^(续表|表|table)\s*([一二三四五六七八九十百\d]+(?:[.-]\d+)*)?\s*[:：.、]?\s*(.*)$", re.IGNORECASE
)
_CONTINUED = re.compile(r"[(（]?\s*(?:续表?|continued|cont\.)\s*[)）]?$", re.IGNORECASE)
_UNIT = re.compile(
    r"(?:[(（\[【]\s*|\s+)(dB[(（][ACZ][）)]|dB|rpm|bar|psi|℃|°C|%|‰|"
    r"[μµmcdkKMG]?(?:g|W|V|A|Ω|m|L|l|Pa|Hz|Wh|Ah|J|N|s)(?:[²³23]|[·/][a-zA-Z]+|[²³]/[a-zA-Z]+)?|"
    r"(?:万|亿)?元(?:/[\w]+)?|工作日|自然日|日|天|小时|分钟|秒|年|月|次|份|项|台|人|"
    r"吨|千克|克|米|公里|平方米|立方米|升|度|千瓦|伏|安培)(?:\s*[)）\]】]|(?=$| / ))"
)
FOOTNOTE = re.compile(r"^(?:注(?:意|释)?\d*|备注|说明|例外(?:条件)?|除外|特别提示|notes?)\s*[:：]|^[*＊※]", re.IGNORECASE)
_PAGE = re.compile(r"^(?:第\s*\d+\s*页(?:\s*共\s*\d+\s*页)?|page\s+\d+(?:\s+of\s+\d+)?)$", re.IGNORECASE)
_CHAPTER = re.compile(
    r"^第[一二三四五六七八九十百零〇\d]+([编章节条款])|^(?:chapter|section)\s+\d+|"
    r"^\d+(?:[.．]\d+)*[.．、]\s*[^\d\s]", re.IGNORECASE,
)
_DECIMAL_SECTION = re.compile(r"^\d+(?:[.．]\d+)+(?=\s+[^\d\s])")
_ITEM = re.compile(r"^(?:[一二三四五六七八九十]+、|[（(][一二三四五六七八九十]+[）)]|(?:事项|子项)[：:])")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?%?")
_ORDINAL = re.compile(r"^(\()?([0-9]{1,6}|[一二三四五六七八九十]{1,3})([.)、])\s*(?=[^\d\s])")
_DIGITS = "〇一二三四五六七八九"
_SERVICE_ACTIONS = frozenset({"新办", "补办", "换办", "续办", "代办", "重办"})
_COLUMN_SUFFIXES = (
    "名称", "编号", "类别", "类型", "事项", "地区", "人群", "对象", "范围", "条件", "材料", "要求",
    "机构", "部门", "单位", "地点", "地址", "电话", "期限", "时限", "日期", "方式", "标准", "金额",
)


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def unit(header: str) -> str:
    match = _UNIT.search(header)
    return match[1] if match else ""


def _label(header: str) -> str:
    return re.sub(r"\s+", "", normalize(_UNIT.sub("", header))).casefold()


def _terms(value: str) -> set[str]:
    if not value:
        return set()
    return {value, *re.findall(r"(?=([\u4e00-\u9fff]{2}))", value)}


def _matching_columns(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    return sum(
        bool(_terms(a) & _terms(b)) or (i == 0 and a in _SERVICE_ACTIONS and b in _SERVICE_ACTIONS)
        for i, (a, b) in enumerate(zip(left, right))
    )


def _ordinal(cell: str) -> tuple[str, bool, int] | None:
    match = _ORDINAL.match(cell)
    if not match or bool(match[1]) != (match[3] == ")"):
        return None
    digits = match[2]
    if digits.isdecimal():
        return match[3], True, int(digits)
    tens, marker, ones = digits.partition("十")
    if len(tens) > 1 or len(ones) > 1 or "十" in ones:
        return None
    number = _DIGITS.index(tens)
    if marker:
        number = 10 * (number or 1) + _DIGITS.index(ones)
    return match[3], False, number


def _linked_cells(row: tuple[str, ...]) -> bool:
    starts = {value[:2] for value in row}
    return any(value[-2:] in starts and value[:2] != value[-2:] for value in row)


def is_caption(text: str) -> bool:
    return len(text) <= 120 and bool(_CAPTION.fullmatch(text.strip()))


def _chapter_level(text: str) -> int | None:
    if chapter := _CHAPTER.match(text):
        return {"编": 1, "章": 2, "节": 3, "条": 4, "款": 5}.get(chapter[1], 2)
    section = _DECIMAL_SECTION.match(text)
    if section and not _UNIT.match(text, section.end()):
        return 2
    return None


def continues_note(previous: str, following: str) -> bool:
    return (not previous.endswith(("。", "！", "？", ".", "!", "?"))
            and not _chapter_level(following)
            and not any(pattern.match(following) for pattern in (FOOTNOTE, _ITEM, _PAGE, _CAPTION)))


def expand(rows: list[list[tuple[str, int, int]]]) -> tuple[list[tuple[str, ...]], int]:
    """Place each (value, rowspan, colspan) once, reserving its whole rectangle."""
    cells = {}
    depth = 1
    width = 0
    size = 0
    for i, row in enumerate(rows):
        j = 0
        for value, height, span in row:
            while (i, j) in cells:
                j += 1
            size += len(value) * height * span
            if (min(height, span) < 1 or i + height > len(rows) or j + span > MAX_COLUMNS
                    or len(cells) + height * span > MAX_CELLS or size > MAX_CHARS):
                raise ValueError("invalid or oversized table span")
            if i < depth and span > 1 and len(row) > 1 and i + 1 < len(rows):
                depth = max(depth, i + 2)
            for r in range(i, i + height):
                for c in range(j, j + span):
                    if (r, c) in cells:
                        raise ValueError("overlapping table cells")
                    cells[r, c] = value
            j += span
        width = max(width, j)
    if width * len(rows) > MAX_CELLS:
        raise ValueError("oversized table")
    grid = [tuple(cells.get((i, j), "") for j in range(width)) for i in range(len(rows))]
    return grid, depth


@dataclass
class _Table:
    id: str
    title: str
    origin: Locator
    positions: tuple[float, ...]
    headers: tuple[str, ...]
    last_page: int | None
    last_row: tuple[str, ...]
    notes: list[str] = field(default_factory=list)
    note_page: int | None = None

    def matches_data(self, rows: list[tuple[str, ...]]) -> bool:
        values = rows[0]
        labels = tuple(map(_label, self.headers))
        candidates = tuple(map(_label, values))
        if any(v in labels for v in candidates) or any(map(unit, values)):
            return False
        numeric = [i for i, v in enumerate(self.last_row) if _NUMBER.fullmatch(v)]
        if numeric:
            return all(_NUMBER.fullmatch(values[i]) for i in numeric)
        if sum(value.endswith(_COLUMN_SUFFIXES) for value in candidates) >= 2:
            return False
        if any(not value or label in value for label, value in zip(labels, candidates)):
            return False
        prior = tuple(map(_label, self.last_row))
        following = tuple(map(_label, rows[1])) if len(rows) > 1 else ()
        if prior == labels or any(_NUMBER.fullmatch(v) for v in (*candidates, *following)):
            return False
        steps = [prior[0], candidates[0]]
        if following:
            steps.append(following[0])
        if any(re.match(r"\d+\.\d", step) for step in steps):
            return False
        start = _ordinal(steps[0])
        if start:
            mark, arabic, number = start
            return all(_ordinal(step) == (mark, arabic, number + i) for i, step in enumerate(steps[1:], 1))
        matches = _matching_columns(prior, candidates)
        if not matches:
            return bool(_matching_columns(prior, following)) and _linked_cells(candidates)
        if matches > 1 or not following or _matching_columns(candidates, following) or _linked_cells(following):
            return True
        lengths = tuple(map(len, prior))
        return len(set(lengths)) > 1 and lengths == tuple(map(len, candidates)) == tuple(map(len, following))

    def continuation(self, page: int | None, title: str, positions: tuple[float, ...],
                     headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> int | None:
        if not self.last_page or page != self.last_page + 1 or len(headers) != len(self.headers):
            return None
        if (not positions or len(positions) != len(self.positions)
                or any(abs(x - y) > 0.012 for x, y in zip(positions, self.positions))):
            return None
        prior = _CAPTION.fullmatch(normalize(self.title))
        current = _CAPTION.fullmatch(normalize(title))
        if not prior or not current:
            return None
        marker = current[1] == "续表" or _CONTINUED.search(current[3])
        if (current[2] and current[2] != prior[2]) or (self.notes and not marker):
            return None
        previous_name = _CONTINUED.sub("", prior[3]).strip()
        name = _CONTINUED.sub("", current[3]).strip()
        if name and name != previous_name:
            return None
        if not marker and not (name and current[2]):
            return None
        if all(_label(a) == _label(b) and (not unit(b) or unit(a) == unit(b))
               for a, b in zip(self.headers, headers)):
            return 1
        if marker and current[2] and name and headers == rows[0] and self.matches_data(rows):
            return 0
        return None


class Layout:
    def __init__(self):
        self.blocks: list[Block] = []
        self.warnings: list[str] = []
        self.headings: dict[int, str] = {}
        self.tables: dict[str, _Table] = {}
        self._previous: _Table | None = None
        self._note_target: _Table | None = None
        self._chars = 0

    def _add(self, text: str, at: Locator, kind: str, **fields) -> None:
        index = len(self.blocks)
        self._chars += len(text)
        if self._chars > MAX_CHARS or index >= 20_000:
            raise ValueError("oversized document")
        self.blocks.append(Block(
            block_id=f"b{index}", locator=at.model_copy(update={"block_index": index}),
            original_text=text, normalized_text=normalize(text), kind=kind,
            heading_path=tuple(v for k, v in self.headings.items() if k < 4),
            section_path=tuple(self.headings.values()), **fields,
        ))

    def text(self, text: str, at: Locator, *, kind="text", level=None, confidence=None) -> None:
        value = text.strip()
        if not value:
            return
        if at.page_number and _PAGE.fullmatch(value):
            self._add(value, at, "page_marker")
            return
        if kind == "text" and not level:
            level = _chapter_level(value) or (5 if _ITEM.match(value) else None)
        if level:
            self.headings = {k: v for k, v in self.headings.items() if k < level}
            self.headings[level] = value[:160]
            self._previous = None
            kind = "heading"
        table = self._note_target
        if (FOOTNOTE.match(value) and table and table.origin.sheet_name == at.sheet_name
                and table.origin.slide_number == at.slide_number
                and (table.last_page == at.page_number or (table.last_page and at.page_number == table.last_page + 1))):
            table.notes.append(value)
            table.note_page = at.page_number
            self._add(value, at.model_copy(update={"table_id": table.id}), "footnote", table_title=table.title)
            return
        self._note_target = None
        self._add(text, at, kind, confidence=confidence)

    def table(self, rows: list[tuple[str, ...]], at: Locator, *, title: str = "",
              positions: tuple[float, ...] = (), depth: int = 1, locations: list[Locator] | None = None) -> None:
        if not rows:
            return
        width = len(rows[0])
        if width > MAX_COLUMNS or width * len(rows) > MAX_CELLS or any(len(r) != width for r in rows):
            raise ValueError("invalid table shape")
        if not title and self.blocks:
            before = self.blocks[-1]
            pos = before.locator
            if (before.kind == "text" and is_caption(before.original_text)
                    and pos.page_number == at.page_number and pos.slide_number == at.slide_number
                    and pos.sheet_name == at.sheet_name):
                title = before.original_text.strip()
                self.blocks[-1] = before.model_copy(update={"kind": "table_title"})
        headers = tuple(" / ".join(dict.fromkeys(s for s in column if s))
                        for column in zip(*rows[:depth]))
        if any(len(label) > 1024 for label in headers):
            raise ValueError("oversized header")
        page = at.page_number
        table = self._previous
        mode = table.continuation(page, title, positions, headers, rows) if table else None
        if mode is None:
            table = _Table(f"t{len(self.tables)}", title, at, positions, headers, page, rows[-1])
            self.tables[table.id] = table
        else:
            table.last_page = page
            table.last_row = rows[-1]
            if mode == 0:
                depth = 0
        self._note_target = self._previous = table
        units = tuple(map(unit, table.headers))
        for i, cells in enumerate(rows):
            where = locations[i] if locations else at
            number = where.row or i + 1
            locator = where.model_copy(update={
                "row": number, "table_id": table.id, "row_id": f"{table.id}.p{page or 0}.r{number}",
            })
            is_header = i < depth or cells == table.headers
            self._add(" | ".join(cells), locator, "table_header" if is_header else "table_row",
                      cells=cells, headers=table.headers, units=units, table_title=table.title,
                      column_positions=positions)

    def finish(self) -> tuple[Block, ...]:
        result = []
        budget = 0
        for block in self.blocks:
            if table := self.tables.get(block.locator.table_id):
                updates = {}
                if table.origin.page_number:
                    bounds = (table.origin.page_number, max(table.last_page, table.note_page or 0))
                    updates["locator"] = block.locator.model_copy(update={"page_range": bounds})
                if block.kind == "table_row":
                    updates["footnotes"] = tuple(table.notes)
                    budget += sum(map(len, table.notes)) + sum(map(len, table.headers))
                    if budget > MAX_CHARS * 4:
                        raise ValueError("oversized table context")
                block = block.model_copy(update=updates)
            result.append(block)
        return tuple(result)
