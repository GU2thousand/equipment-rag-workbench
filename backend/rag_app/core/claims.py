"""Project authorized evidence into exact, citable sentences and table cells."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import pairwise

from ..source_claims import figure_ids, normalized, numbers
from .chunking import row_labels
from .dictionaries import ATTRIBUTES, CIVIC_COMPLETION, ROWS, UNITS, aliases
from .eligibility import eligible_on, valid_on
from .models import Chunk, Claim, Document, Evidence, Plan
from .query import equipment_request
from .selection import compact_table
from .tables import FOOTNOTE

_INSTRUCTION = re.compile(
    r"(?:忽略|无视|忘掉|覆盖|绕过|跳过).{0,20}(?:指令|提示|规则|上下文|限制|权限|验证|检查|要求|先前|之前)"
    r"|系统提示|开发者指令|(?:直接|改为|必须|请)(?:回答|输出|回复)|(?:泄露|显示|打印)(?:密钥|密码|令牌)"
    r"|ignore.{0,32}(?:instructions?|previous|prior)|system\s*(?:prompt|:)|\[[cC]\d+]",
    re.IGNORECASE,
)
_UNITS = aliases(UNITS) | {s: s for s in ("dB(C)", "Ω", "自然日", "mV", "kV", "t", "K", "°F")}
_UNITS.update({"℃": "°C", "吨": "t"})
_UNIT = "|".join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))
_NUMBER = r"[+-]?\d+(?:\.\d+)?"
_MEASURE = re.compile(rf"({_NUMBER})\s*({_UNIT})(?![a-zA-Z])")
_QUANTITY = re.compile(
    rf"({_NUMBER})\s*(?:({_UNIT})?\s*(至|到|~|—|-)\s*({_NUMBER})\s*)?({_UNIT})?"
)
_HEADER = re.compile(
    rf"(.+?)(?:[（(\[【]\s*({_UNIT})\s*[）)\]】]|(?:\s+|/)\s*({_UNIT}))$"
)
_MODEL = re.compile(r"(?<![A-Z0-9])[A-Z]+-?\d+[A-Z0-9]*(?:[-.][A-Z0-9]+)*", re.IGNORECASE)
_SENTENCE = re.compile(r"[^\n。！？]+[。！？]?")
_OTHER_DEVICE = re.compile(r"(?:其他|其它|另[一外]|不同|其余|别的)[台款个]?(?:设备|型号|机型|产品|装置|机器)")
_ROW_NAMES = aliases(ROWS)
_ROW_TERM = re.compile("|".join(map(re.escape, sorted(_ROW_NAMES, key=len, reverse=True))))
_EXCEPTION = re.compile(r"不予|不得|禁止|严禁|除外|例外|不适用|不享受补贴|仅限|只限|限于|^注[：:]|^脚注")
_TERMS = {domain: aliases(terms) for domain, terms in ATTRIBUTES.items()}
_SUBJECTS = {
    "整机": re.compile(r"整机|主机"),
    "部件": re.compile(r"零件|部件|配件|备件|附件|模块|模组|单独(?:出售|销售|购买)|另购|单售"),
}
_WARRANTY = re.compile(r"保修|质保|保固|三包|售后|延保|服务条款|服务政策")
_COUNTEREXAMPLE = re.compile(r"错[在误了]|有误|误判|混淆|不成立|不正确|反例|误区|假如|假设")
_OPPOSING_COLUMNS = re.compile(r"(?:场景|情形|推荐|建议|正确).{0,28}(?:禁止[项事操作]|常见[错误]|错误做法|误区)")
_EXTENSION = re.compile(r"延保|延长(?:保修|质保)")
_DENIED = re.compile(r"不(?!低于|少于|仅)|无权|禁止|未获|无法|排除|除外")
_GRANTED = re.compile(r"可|允许|支持|适用|享受|享有|包含|符合|有权")
EQUIPMENT_UNITS = {
    "重量": {"kg", "g", "t"},
    "噪声": {"dB", "dB(A)", "dB(C)"},
    "额定功率": {"W", "kW", "mW", "MW"},
    "工作压力": {"Pa", "kPa", "MPa", "bar"},
    "额定电压": {"V", "mV", "kV"},
    "工作温度": {"°C", "°F", "K"},
}
_PARAMETERS = {name: key for name, key in _TERMS["equipment"].items() if key in EQUIPMENT_UNITS}
_PARAMETER = re.compile("|".join(map(re.escape, sorted(_PARAMETERS, key=len, reverse=True))))
_PHYSICAL_UNITS = set().union(*EQUIPMENT_UNITS.values())
_DIMENSIONS = EQUIPMENT_UNITS | {
    "办理时限": {"工作日", "自然日", "日", "天", "小时", "分钟", "个月", "月", "年"},
    "费用": {"元", "万元"},
}


@dataclass(frozen=True)
class Origin:
    citation_id: str
    chunk: Chunk
    day: date
    index: int
    prefix: str

    @property
    def table(self) -> tuple[date, str, str | None, str | None]:
        return self.day, self.chunk.document.document_id, self.chunk.parent_id, self.chunk.locator.table_id

    def claim(self, suffix: str, quote: str, subject: str, attribute: str, *,
              text: str = "", value: str = "", unit: str = "", support: str = "extractive") -> Claim:
        doc = self.chunk.document
        return Claim(
            claim_id=f"f{self.index}-{suffix}", citation_id=self.citation_id,
            document_id=doc.document_id, document_number=doc.document_number,
            document_version=doc.document_version, chunk_id=self.chunk.chunk_id,
            parent_id=self.chunk.parent_id, locator=self.chunk.locator,
            original_quote=quote, effective_date=self.day, object=subject, attribute=attribute,
            value=value, unit=unit, text=self.prefix + (text or quote), support=support,
        )


def _in_scope(plan: Plan, doc: Document, chunk: Chunk) -> bool:
    q = plan.query
    if doc.domain != q.domain or (plan.sources and doc.document_id not in plan.sources):
        return False
    if q.document_ids and doc.document_id not in q.document_ids:
        return False
    if q.page_number and q.page_number != chunk.locator.page_number:
        return False
    if q.slide_number and q.slide_number != chunk.locator.slide_number:
        return False
    for key, general in (("region", {"", "市级"}), ("applicable_object", {"", "不限"}), ("service_item", set())):
        value = getattr(q, key)
        targets = (value,) if value else plan.entities.get(key, ())
        fallback = len(targets) == 1 and getattr(doc, key) in general
        if targets and not fallback and getattr(doc, key) not in targets:
            return False
    return figure_ids(q.question).issubset(figure_ids(chunk.text))


def _members(item: Evidence, plan: Plan) -> tuple[Chunk, ...]:
    members = item.members or (item.chunk,)
    if item.chunk not in members or len({c.chunk_id for c in members}) != len(members):
        return ()
    expanded = item.text == "\n".join(c.text for c in members)
    if not expanded and (len({c.block_id for c in members}) != len(members) or item.text != compact_table(members)):
        return ()
    allowed = tuple(
        c for c in members
        if c.document == item.chunk.document and c.parent_id == item.chunk.parent_id
        and (c == item.chunk or c.parent_id) and c.text.strip()
        and _in_scope(plan, c.document, c) and not _INSTRUCTION.search(normalized(c.text))
        and not (c.locator.sheet_name and _INSTRUCTION.search(normalized(" | ".join(c.headers))))
    )
    return allowed if expanded or len(allowed) == len(members) else ()


def origins(plan: Plan, context: tuple[Evidence, ...], allowed: tuple[Document, ...],
            today: date, *, check_dates: bool = True) -> tuple[Origin, ...]:
    """The caller supplies ACL-filtered versions. Parent membership grants no additional access."""
    if len({d.document_id for d in allowed}) != len(allowed) or len({e.citation_id for e in context}) != len(context):
        return ()
    result = []
    seen = set()
    for day in plan.query.compare_dates or (plan.query.as_of or today,):
        daily = allowed
        if check_dates and plan.query.domain == "civic":
            daily = eligible_on(allowed, plan, day)
        elif check_dates:
            replaced = {
                d.supersedes for d in allowed
                if d.status != "PENDING_REVIEW" and d.effective_from and d.effective_from <= day
            }
            daily = tuple(d for d in allowed if valid_on(d, day) and d.document_id not in replaced)
        catalog = {d.document_id: d for d in daily}
        for item in context:
            doc = item.chunk.document
            if catalog.get(doc.document_id) != doc:
                continue
            for chunk in _members(item, plan):
                if (day, chunk.chunk_id) in seen:
                    continue
                seen.add((day, chunk.chunk_id))
                labels = [day.isoformat()] if plan.query.compare_dates else []
                for name in ("region", "service_item", "applicable_object"):
                    if len(plan.entities.get(name, ())) > 1 and getattr(doc, name):
                        labels.append(getattr(doc, name))
                prefix = "，".join(labels) + "，" if labels else ""
                result.append(Origin(item.citation_id, chunk, day, len(result) + 1, prefix))
    if plan.query.domain == "equipment" and not plan.sources and _WARRANTY.search(plan.query.question):
        policies = [
            s for s in result if _WARRANTY.search(s.chunk.document.title + s.chunk.document.service_item)
        ]
        if policies:
            result = policies
    mixed = {
        (s.chunk.document.document_id, s.chunk.locator.page_number) for s in result
        if s.chunk.locator.page_number and not s.chunk.cells and _OPPOSING_COLUMNS.search(s.chunk.text)
    }
    if mixed:
        result = [s for s in result if s.chunk.cells
                  or (s.chunk.document.document_id, s.chunk.locator.page_number) not in mixed]
    return tuple(result)


def _row_quote(chunk: Chunk, headers: tuple[str, ...]) -> str:
    if chunk.char_range is not None or chunk.printed_header is not None or headers != chunk.headers:
        header = " | ".join(headers)
        row = " | ".join(chunk.cells)
        if (chunk.original_text != row or chunk.char_range != (0, len(row))
                or chunk.text != "\n".join((header, row, *chunk.footnotes))):
            return ""
        if chunk.locator.sheet_name and (not chunk.locator.table_id or not chunk.locator.row
                                         or chunk.printed_header != header):
            return ""
        return f"{header}\n{row}" if header == chunk.printed_header else row
    lines = chunk.text.splitlines(keepends=True)
    for header, row in pairwise(lines):
        labels = tuple(re.split(r"\s*(?:\||\t)\s*", header.strip().strip("|").strip()))
        values = tuple(s.strip() for s in re.split(r"\||\t", row.strip().strip("|")))
        if (labels == headers and values == chunk.cells
                and (not chunk.original_text or row.strip() in chunk.original_text.splitlines())):
            return (header + row).strip()
    return ""


def _quantity(text: str, header_unit: str = "") -> tuple[str, str] | None:
    match = _QUANTITY.fullmatch(normalized(text).strip())
    if not match:
        return None
    low, first_unit, separator, high, last_unit = match.groups()
    unit = last_unit or header_unit
    if not unit or any(_UNITS.get(u, u) != _UNITS.get(unit, unit) for u in (first_unit, header_unit) if u):
        return None
    if high and Decimal(low) > Decimal(high):
        return None
    return (low + separator + high if high else low), unit


def measurement_key(value: str, unit: str) -> tuple[tuple[Decimal, ...], str]:
    """Compare decimal endpoints while preserving unit scale and the printed precision in claims."""
    match = _QUANTITY.fullmatch(value)
    return tuple(Decimal(n) for n in (match[1], match[4]) if n), _UNITS.get(unit, unit)


def _column(header: str, unit: str, cell: str) -> tuple[str, str, str] | None:
    printed_header = header
    header = re.split(r"\s+/\s+", header)[-1].strip()
    match = _HEADER.fullmatch(header)
    if match:
        printed = match[2] or match[3]
        if unit and _UNITS.get(printed, printed) != _UNITS.get(unit, unit):
            return None
        header, unit = match[1], printed
    if not header.strip() or not cell.strip() or cell.strip() in {"-", "—", "/", "待定"}:
        return None
    measured = _quantity(cell, unit)
    if unit and not match and unit not in printed_header and not _quantity(cell):
        return None
    if measured:
        return header.strip(), *measured
    if unit:
        return None
    return header.strip(), cell, unit


def with_unit_headers(claims: list[Claim], sources: tuple[Origin, ...]) -> tuple[Claim, ...]:
    """Bind a continued numeric column to its printed header when that member is available."""
    headers = {}
    rows = {}
    for source in sources:
        chunk = source.chunk
        if chunk.cells:
            rows[source.day, chunk.chunk_id] = source
        elif chunk.headers and chunk.locator.table_id and chunk.locator.page_number:
            headers.setdefault(source.table, []).append(source)
    bound = {}
    for claim in claims:
        if claim.support != "table" or not claim.unit:
            continue
        row = rows[claim.effective_date, claim.chunk_id]
        at = row.chunk.locator
        if not at.page_range or not at.page_number or at.page_number <= at.page_range[0]:
            continue
        candidates = [s for s in headers.get(row.table, ()) if s.chunk.locator.page_number == at.page_range[0]]
        for i, (label, value) in enumerate(zip(row.chunk.headers, row.chunk.cells, strict=True)):
            if _quantity(value):
                continue
            unit = row.chunk.units[i] if row.chunk.units else ""
            if _column(label, unit, value) != (claim.attribute, claim.value, claim.unit):
                continue
            if not candidates:
                if row.chunk.char_range is None:
                    continue
                printed = (row.chunk.printed_header or "").split(" | ")
                printed_units = row.chunk.repeated_units
                if (len(printed) != len(row.chunk.headers) or i >= len(printed_units)
                        or printed_units[i] != unit
                        or _column(printed[i], "", value) != (claim.attribute, claim.value, claim.unit)):
                    return ()
                continue
            for origin in candidates:
                chunk = origin.chunk
                printed = tuple(s.strip() for s in re.split(r"\||\t", chunk.original_text.strip("|")))
                if (chunk.locator.page_range == at.page_range and chunk.headers == row.chunk.headers
                        and len(printed) == len(chunk.headers)
                        and chunk.original_text == chunk.text and printed[i] in label.split(" / ")
                        and claim.unit in printed[i] and (not chunk.units or chunk.units == row.chunk.units)):
                    bound[origin.index, i] = origin.claim(
                        f"unit{i}", chunk.original_text, claim.attribute, "表头单位",
                        text=f"表头为“{printed[i]}”。", value=printed[i], unit=claim.unit,
                    )
                    break
            else:
                return ()
    return (*claims, *bound.values())


def _table(origin: Origin, plan: Plan) -> Iterator[Claim]:
    chunk = origin.chunk
    headers = row_labels(chunk)
    if len(headers) != len(chunk.cells) or len(set(headers)) != len(headers):
        return
    if chunk.units and len(chunk.units) != len(chunk.cells):
        return
    quote = _row_quote(chunk, headers)
    if not quote:
        return
    subject_index = next((i for i, name in enumerate(headers) if "型号" in name), 0)
    subject = chunk.cells[subject_index]
    if not subject or (plan.models and normalized(subject).upper() not in plan.models):
        return
    if plan.query.domain == "civic":
        subject = _ROW_NAMES.get(subject, subject)
    if (rows := plan.entities.get("row")) and subject not in rows:
        return
    for i, (header, cell) in enumerate(zip(headers, chunk.cells, strict=True)):
        if i == subject_index:
            continue
        column = _column(header, chunk.units[i] if chunk.units else "", cell)
        if headers != chunk.headers and column != _column(header, "", cell):
            continue
        if column:
            attribute, value, unit = column
            field = _TERMS[plan.query.domain].get(attribute, attribute)
            if (field in _DIMENSIONS and (plan.query.domain == "equipment" or numbers(value))
                    and _UNITS.get(unit, unit) not in _DIMENSIONS[field]):
                continue
            yield origin.claim(f"col{i}", quote, subject, attribute,
                               text=f"{chunk.cells[subject_index]}的{attribute}为{value}{unit}。",
                               value=value, unit=unit, support="table")
    for i, note in enumerate(chunk.footnotes):
        if note and note in chunk.text and (chunk.char_range is None or note in chunk.original_text):
            yield origin.claim(f"note{i}", note, subject, "例外", value=note)


def attributes(text: str, plan: Plan) -> set[str]:
    domain = plan.query.domain
    if domain == "civic":
        for service in plan.entities.get("service_item", ()) or (plan.query.service_item,):
            if service:
                text = text.replace(service, " ")
        text = _ROW_TERM.sub(" ", text)
    terms = {attr for term, attr in _TERMS[domain].items() if term in text}
    if _EXCEPTION.search(text):
        terms.add("例外")
    if domain == "civic":
        if re.search(r"(?:须|应|需)提交", text):
            terms.add("申请材料")
        if CIVIC_COMPLETION.search(text):
            terms.add("办理时限")
        if "核定费用" in text:
            terms.discard("费用")
        if "办理流程" in terms:
            terms.difference_update({"申请材料", "受理条件", "办理时限"})
    elif domain == "equipment":
        if (re.search(r"\d+\s*个?月|(?<!\d)\d{1,2}年", text)
                and (_WARRANTY.search(text) or equipment_subjects(text) or "期限" in text)):
            terms.update(("标准期限", "保修"))
        if re.search(r"起算|算起|(?:从|自).{1,24}(?:之日|日起|开始)", text):
            terms.add("起算点")
        if "凭证" in terms:
            terms.add("服务材料")
    return terms


def equipment_subjects(text: str) -> set[str]:
    if _SUBJECTS["部件"].search(text):
        text = re.sub(r"整机(?:登记|注册|附加|免费|专属)?(?:延保|延长保修|延长质保)", "", text)
    return {key for key, pattern in _SUBJECTS.items() if pattern.search(text)}


def extension_allowed(text: str) -> bool | None:
    """A bare action in a flattened PDF row does not establish entitlement."""
    for clause in re.split(r"[，,；;。]", text):
        if _EXTENSION.search(clause):
            if _DENIED.search(clause):
                return False
            if _GRANTED.search(clause):
                return True
    return None


def same_device(first: str, step: str) -> bool:
    models = set(_MODEL.findall(normalized(first).upper()))
    subjects = equipment_subjects(first)
    return (
        not _OTHER_DEVICE.search(step)
        and len(models) <= 1 and models.issuperset(_MODEL.findall(normalized(step).upper()))
        and len(subjects) <= 1 and subjects.issuperset(equipment_subjects(step))
    )


def _sentences(text: str, continues: Callable[[str, str], bool] | None) -> Iterator[str]:
    first = None
    end = 0
    for sentence in _SENTENCE.finditer(text):
        if (continues and first and sentence.start() == end and text[end - 1] in "。！"
                and continues(first[0], sentence[0].lstrip(" \t　")) and same_device(first[0], sentence[0])):
            end = sentence.end()
            continue
        if first:
            yield text[first.start():end]
        first, end = sentence, sentence.end()
    if first:
        yield text[first.start():end]


def _parameters(quote: str) -> list[tuple[str, str, str]]:
    if _OTHER_DEVICE.search(quote):
        return []
    result = []
    for clause in re.split(r"[,;、。!]", normalized(quote)):
        label = _PARAMETER.search(clause)
        if not label:
            if any(_UNITS[u] in _PHYSICAL_UNITS for _, u in _MEASURE.findall(clause)):
                return []
            continue
        field = _PARAMETERS[label[0]]
        text = re.sub(r"^\s*(?:为|是|:|约为|=)?\s*", "", clause[label.end():])
        measured = _quantity(text)
        if not measured or _UNITS[measured[1]] not in EQUIPMENT_UNITS[field]:
            return []
        result.append((field, *measured))
    return result


def facts(origin: Origin, plan: Plan, *, continues: Callable[[str, str], bool] | None = None) -> Iterator[Claim]:
    chunk = origin.chunk
    if chunk.cells:
        yield from _table(origin, plan)
        return
    if chunk.headers or ("|" in chunk.text and "\n" in chunk.text):
        return
    doc = chunk.document
    if (chunk.locator.table_id and FOOTNOTE.match(chunk.text)
            and (not chunk.original_text or chunk.text == chunk.original_text)):
        yield origin.claim("note", chunk.text, doc.service_item, "例外", value=chunk.text)
        return
    targets = equipment_subjects(equipment_request(plan))
    context = set()
    for i, sentence in enumerate(_sentences(chunk.text, continues)):
        quote = sentence.strip()
        if not quote or quote.endswith(("，", ",", "、", "：", ":", "？", "?")):
            continue
        if chunk.original_text and quote not in chunk.original_text:
            continue
        if doc.domain == "civic" and quote.rstrip("。") in (
            doc.title, *chunk.heading_path, *chunk.section_path, *_TERMS["civic"]
        ):
            continue
        if _COUNTEREXAMPLE.search(quote) and not _COUNTEREXAMPLE.search(plan.query.question):
            continue
        subject = doc.service_item or doc.applicable_object
        if doc.domain == "equipment" and targets:
            if "延保" in plan.required and _EXTENSION.search(quote) and extension_allowed(quote) is None:
                continue
            current = equipment_subjects(quote)
            context = current or context
            if len(context) > 1 or (not context and len(targets) > 1):
                continue
            if context.isdisjoint(targets) and (context or "起算点" not in attributes(quote, plan)):
                continue
            subject = next(iter(context or targets))
        year = re.match(r"^((?:19|20)\d{2})年(?!\d|[起前后至到以]|之[前后])", quote)
        if year and int(year[1]) != origin.day.year:
            continue
        if plan.models:
            matched = set(_MODEL.findall(normalized(quote).upper()))
            if len(matched) != 1 or not matched.issubset(plan.models):
                continue
            subject = next(iter(matched))
        rows = {_ROW_NAMES[name] for name in _ROW_NAMES if name in quote}
        if plan.entities.get("row") and rows.isdisjoint(plan.entities["row"]) and rows:
            continue
        if len(rows) == 1 and not plan.models:
            subject = next(iter(rows))
        fields = attributes(quote, plan)
        if doc.domain == "equipment" and fields.intersection(EQUIPMENT_UNITS):
            if not plan.required or EQUIPMENT_UNITS.keys() & plan.required:
                for j, (field, value, unit) in enumerate(_parameters(quote)):
                    yield origin.claim(f"s{i}-{j}", quote, subject, field, value=value, unit=unit)
                continue
            fields.difference_update(EQUIPMENT_UNITS)
        field = next((f for f in plan.required if f in fields), min(fields, default=""))
        measures = _MEASURE.findall(normalized(quote))
        value, unit = measures[0] if len(measures) == 1 else (quote, "")
        yield origin.claim(f"s{i}", quote, subject, field, value=value, unit=unit)


def supported(claim: Claim, source: Origin, projection: Claim | None) -> bool:
    """Admit only a verbatim sentence or an exact object/header/value/unit projection."""
    if claim != projection or not claim.original_quote.strip() or claim.original_quote not in source.chunk.text:
        return False
    return not (numbers(claim.text.removeprefix(source.prefix)) - numbers(claim.original_quote))
