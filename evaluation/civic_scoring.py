"""Deterministic post-run checks. No question, gold or source lookup goes back to the engine."""

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping

from rag_app.core.calculations import CalculationError, compute
from rag_app.core.dictionaries import CIVIC, EQUIPMENT, ROWS, aliases
from rag_app.core.models import Chunk, Claim, Locator, Plan, Result
from rag_app.core.selection import child_only, compact_table, in_scope
from rag_app.core.tables import FOOTNOTE

LANES = ("dense", "bm25", "fused", "reranked", "final")
CUTOFFS = (1, 3, 5, 10)
ROW_NAMES = aliases(ROWS)
NEGATION = re.compile(
    r"(?:并非|不是|无需|无须|不需|不必|不用|不得|禁止|不能|不含|不予|不|未|非|无|免交|免于)[再另行需须可要提交提供办理满足超过为包括列入]{0,10}$"
)
NUMBER = r"[0-9]+(?:\.[0-9]+)?"
GROUPED_INTEGER = re.compile(r"(?<![\d.])(?<!\d{4}-\d{2}-)[0-9]{1,3}(?:,[0-9]{3})+(?!\d)")
QUANTITY = re.compile(rf"[+-]?{NUMBER}(?:工作日|自然日|个月|小时|分钟|万元|元|%|天|年|份|人)")
HEADING_VALUE = re.compile(rf"(工作日|自然日|个月|小时|分钟|万元|元|%|天|份)\)?[:=]({NUMBER})(?![.\d])")
MONEY = re.compile(r"(?<![\d.])([0-9]+\.[0-9]+)(?=元)")
CITATION = re.compile(r"\[([\w.:-]+)\]")
CITATION_GROUP = re.compile(rf"(?:{CITATION.pattern})+")


def case_digest(case: dict) -> str:
    encoded = json.dumps(case, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def validate_label(label: dict) -> None:
    """Reject incomplete gold and document-only evidence before using a label."""
    expected = label["expected_behavior"]
    if expected not in ("answered", "refused", "clarify"):
        raise ValueError("unknown behavior")
    code = label["reason_code"]
    if not isinstance(code, str) or not code.strip() or (expected == "answered") != (code == "OK"):
        raise ValueError("invalid reason code")
    for name in ("allowed_sources", "forbidden_sources", "gold_answer_points"):
        values = label[name]
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError(f"invalid {name}")
        if len(values) != len(set(values)):
            raise ValueError(f"duplicate {name}")
    allowed = set(label["allowed_sources"])
    if allowed.intersection(label["forbidden_sources"]):
        raise ValueError("overlapping source sets")
    groups = label["required_evidence_groups"]
    if not isinstance(groups, list):
        raise TypeError("expected a list of evidence groups")
    if expected == "answered" and not (label["gold_answer_points"] and groups):
        raise ValueError("missing facts or evidence")
    if expected != "answered" and (groups or label["gold_answer_points"]):
        raise ValueError("negative cases cannot require positive facts")
    seen = set()
    for group in groups:
        if set(group) != {"any_of"} or not isinstance(group["any_of"], list) or not group["any_of"]:
            raise ValueError("empty evidence group")
        alternatives = frozenset(json.dumps(ref, sort_keys=True) for ref in group["any_of"])
        if alternatives in seen:
            raise ValueError("duplicate evidence group")
        seen.add(alternatives)
        for ref in group["any_of"]:
            if (
                ref["document_id"] not in allowed
                or not isinstance(ref["quote"], str)
                or not ref["quote"].strip()
            ):
                raise ValueError("missing allowed document or quote")
            locator = {k: v for k, v in ref.items() if k not in ("document_id", "quote")}
            Locator.model_validate(locator)


def _normalize(text: str) -> str:
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("−", "-")
    if "," in text:
        text = GROUPED_INTEGER.sub(lambda match: match[0].replace(",", ""), text)
    return text


def _facts(text: str) -> str:
    text = re.sub(r"(?<=\d)个(?=工作日|自然日)", "", _normalize(text))
    text = HEADING_VALUE.sub(r"\2\1", text)
    return MONEY.sub(lambda m: m[1].rstrip("0").rstrip("."), text)


def _contains(text: str, part: str, *, check_polarity: bool = False) -> bool:
    if not part:
        return False
    pattern = re.escape(part)
    if part[0].isdigit() or re.match(r"[+-]\d", part):
        pattern = r"(?<![\d.+-])" + pattern
    if part[-1].isdigit():
        pattern += r"(?![\d.])"
    if QUANTITY.fullmatch(part):
        pattern += r"(?![/每])"
    matches = list(re.finditer(pattern, text))
    if not matches or not check_polarity:
        return bool(matches)
    return all(not NEGATION.search(text[: m.start()]) for m in matches)


def _column_headers(chunk: Chunk) -> tuple[str, ...]:
    if chunk.locator.sheet_name:
        return tuple(name.rsplit(" / ", 1)[-1] for name in chunk.headers)
    return chunk.headers


def _separate_header(chunk: Chunk) -> bool:
    return bool(
        chunk.cells
        and (chunk.printed_header is not None or chunk.char_range is not None)
        and chunk.printed_header != " | ".join(_column_headers(chunk))
    )


def _source_text(chunk: Chunk) -> str:
    if _separate_header(chunk):
        return _normalize(chunk.original_text)
    text = _normalize(chunk.text)
    if chunk.footnotes:
        original = _normalize(chunk.original_text)
        for note in chunk.footnotes:
            note = _normalize(note)
            if note and note not in original:
                text = text.replace(note, " ")
    return text


def _first_page_header(header: Chunk, row: Chunk) -> bool:
    first, at = header.locator, row.locator
    return bool(
        first.table_id
        and first.table_id == at.table_id
        and at.page_range
        and first.page_number == at.page_range[0]
        and (not first.page_range or first.page_range == at.page_range)
        and at.page_number
        and first.page_number < at.page_number <= at.page_range[1]
        and first.slide_number == at.slide_number
        and first.sheet_name == at.sheet_name
        and header.document == row.document
        and header.parent_id == row.parent_id
        and not header.cells
        and header.headers == row.headers
        and (not header.units or header.units == row.units)
        and header.original_text == header.text
    )


def _matches(
    group: dict, chunk: Chunk, visible: str, headers: tuple[Chunk, ...] = (), *, indexed: bool = False
) -> bool:
    for ref in group["any_of"]:
        if ref["document_id"] != chunk.document.document_id:
            continue
        if any(
            getattr(chunk.locator, key) != value
            for key, value in ref.items()
            if key not in ("document_id", "quote", "page_range")
        ):
            continue
        if ref.get("page_range") and tuple(ref["page_range"]) != chunk.locator.page_range:
            continue
        quote = _normalize(ref["quote"])
        if _contains(_source_text(chunk), quote) and _contains(_normalize(visible), quote):
            return True
        if not _separate_header(chunk) or not chunk.original_text or chunk.original_text not in visible:
            continue
        if indexed:
            projected = " | ".join(chunk.headers) + "\n" + chunk.original_text
            if quote == _normalize(projected) and projected in visible:
                return True
        elif any(
            _first_page_header(header, chunk)
            and quote == _normalize(header.original_text + "\n" + chunk.original_text)
            for header in headers
        ):
            return True
    return False


def _ranks(result: Result | None, groups: list, chunks: Mapping[str, Chunk]) -> dict:
    candidates = result.retrieval.candidates if result else ()
    trace = result.retrieval.trace if result else {}
    known = {hit.chunk.chunk_id: hit.chunk for hit in candidates}
    lanes = {}
    for name in LANES:
        if name == "final":
            ordered = [(i, hit.chunk) for i, hit in enumerate(candidates, 1)]
        else:
            ordered = []
            for i, item in enumerate(trace.get(name, []), 1):
                key = item["chunk_id"]
                chunk = known.get(key) or chunks.get(key)
                if (
                    chunk
                    and item.get("document_id", chunk.document.document_id) != chunk.document.document_id
                ):
                    chunk = None
                ordered.append((item.get("rank", i), chunk))
        lanes[name] = {
            "available": name == "final" or bool(ordered),
            "first_ranks": [
                min(
                    (
                        rank
                        for rank, chunk in ordered
                        if chunk and _matches(group, chunk, chunk.text, indexed=True)
                    ),
                    default=None,
                )
                for group in groups
            ],
            "unresolved_ranks": [rank for rank, chunk in ordered if not chunk],
        }
    return lanes


def _ratio(numerator: float, denominator: int, pending: int = 0) -> dict:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "pending": pending,
        "value": numerator / denominator if denominator else None,
    }


def _rank_metrics(rows: list[dict], lane: str) -> dict:
    entries = [r["retrieval"][lane] for r in rows if r["retrieval"][lane]["first_ranks"]]
    metrics = {}
    for k in CUTOFFS:
        found = complete = resolved = resolved_cases = total = 0
        group_rr = case_rr = 0.0
        rr_cases = rr_groups = 0
        for entry in entries:
            ranks = entry["first_ranks"]
            total += len(ranks)
            unknown = min(entry["unresolved_ranks"], default=k + 1)
            matches = [rank for rank in ranks if rank and rank <= k]
            found += len(matches)
            resolved += len(matches) if unknown <= k else len(ranks)
            complete += len(matches) == len(ranks)
            resolved_cases += len(matches) == len(ranks) or unknown > k
            best = min(matches, default=k + 1)
            if unknown > k or best < unknown:
                rr_cases += 1
                case_rr += 1 / best if best <= k else 0
            for rank in ranks:
                if unknown > k or (rank and rank < unknown):
                    rr_groups += 1
                    group_rr += 1 / rank if rank and rank <= k else 0
        metrics[f"recall@{k}"] = _ratio(found, resolved, total - resolved)
        metrics[f"case_recall@{k}"] = _ratio(complete, resolved_cases, len(entries) - resolved_cases)
        if k in (5, 10):
            metrics[f"mrr@{k}"] = _ratio(case_rr, rr_cases, len(entries) - rr_cases)
            metrics[f"group_mrr@{k}"] = _ratio(group_rr, rr_groups, total - rr_groups)
    if not any(entry["available"] for entry in entries):
        return {key: _ratio(0, 0) for key in metrics}
    return metrics


def _column_pattern(attribute: str, unit: str) -> re.Pattern:
    label = re.escape(_normalize(attribute))
    if not unit:
        return re.compile(label)
    unit = re.escape(_normalize(unit))
    return re.compile(rf"{label}(?:\({unit}\)|\[{unit}\]|【{unit}】|/?{unit})?")


def _table_support(claim: Claim, chunk: Chunk, quote: str, text: str) -> bool:
    if not (claim.value and claim.attribute and chunk.cells and len(chunk.cells) == len(chunk.headers)):
        return False
    value = _facts(claim.value)
    unit = _normalize(claim.unit)
    attribute = _normalize(claim.attribute)
    headers = _column_headers(chunk)
    if len(set(headers)) != len(headers):
        return False
    subject = _normalize(next((c for h, c in zip(headers, chunk.cells) if "型号" in h), chunk.cells[0]))
    key = ROW_NAMES.get(subject, subject) if chunk.document.domain == "civic" else subject
    if not subject or _normalize(claim.object) != key or subject not in quote or subject not in text:
        return False
    if attribute not in text or not _contains(text, _facts(claim.value + claim.unit), check_polarity=True):
        return False
    rest = text.replace(_facts(claim.value + claim.unit), "", 1).replace(attribute, "", 1)
    if subject not in rest or rest.replace(subject, "", 1).strip("的为是:,。;()"):
        return False
    separate = _separate_header(chunk)
    if chunk.printed_header is not None or chunk.char_range is not None or headers != chunk.headers:
        heading = " | ".join(headers)
        if chunk.locator.sheet_name and (
            not chunk.locator.table_id or not chunk.locator.row or chunk.printed_header != heading
        ):
            return False
        row = " | ".join(chunk.cells)
        if (
            chunk.original_text != row
            or chunk.char_range != (0, len(row))
            or chunk.text != "\n".join((heading, row, *chunk.footnotes))
            or claim.original_quote != (row if separate else heading + "\n" + row)
        ):
            return False
    label = _column_pattern(attribute, unit)
    for i, (header, cell) in enumerate(zip(chunk.headers, chunk.cells)):
        column = _normalize(header.rsplit(" / ", 1)[-1])
        if (
            not label.fullmatch(column)
            or _normalize(cell) not in quote
            or (not separate and attribute not in quote)
        ):
            continue
        if value != _facts(cell) and value + unit != _facts(cell):
            continue
        declared = chunk.units[i] if i < len(chunk.units) else ""
        if declared and unit != _normalize(declared):
            continue
        if unit and ((not separate and unit not in quote) or unit not in column + _facts(cell)):
            continue
        return True
    return False


def _needs_header(term: Claim, row: Chunk) -> bool:
    if term.support != "table" or not term.unit or not _separate_header(row):
        return False
    at = row.locator
    if not at.page_range or not at.page_number or at.page_number == at.page_range[0]:
        return False
    printed = (row.printed_header or "").split(" | ")
    column = _column_pattern(term.attribute, term.unit)
    for i, (label, cell) in enumerate(zip(row.headers, row.cells)):
        if column.fullmatch(_normalize(label.rsplit(" / ", 1)[-1])) and _facts(cell) == _facts(term.value):
            return not (
                len(printed) == len(row.headers)
                and i < len(row.repeated_units)
                and row.repeated_units[i] == term.unit
                and term.unit in printed[i]
                and column.fullmatch(_normalize(printed[i]))
            )
    return False


def _header_rows(claim: Claim, header: Chunk, supported: list[tuple[Claim, Chunk]]) -> Iterator[Claim]:
    if not claim.unit or claim.unit not in claim.value or header.original_text != claim.original_quote:
        return
    printed = [part.strip() for part in re.split(r"\||\t", header.original_text.strip("|"))]
    if len(printed) != len(header.headers):
        return
    column = _column_pattern(claim.object, claim.unit)
    for term, row in supported:
        if (
            term.support != "table"
            or term.attribute != claim.object
            or term.unit != claim.unit
            or term.effective_date != claim.effective_date
            or not _first_page_header(header, row)
        ):
            continue
        for i, (label, cell) in enumerate(zip(row.headers, row.cells)):
            if (
                printed[i] == claim.value
                and printed[i] in label.split(" / ")
                and column.fullmatch(_normalize(label.rsplit(" / ", 1)[-1]))
                and _facts(cell) == _facts(term.value)
            ):
                yield term
                break


def _comparison_prefix(result: Result, chunk: Chunk) -> str:
    plan = result.plan
    question = _normalize(plan.query.question)
    labels = []
    for field in ("region", "service_item", "applicable_object"):
        values = {_normalize(value) for value in plan.entities.get(field, ()) if value}
        if len(values) < 2 or getattr(plan.query, field):
            continue
        label = _normalize(getattr(chunk.document, field))
        if label not in values or any(value not in question for value in values):
            return ""
        labels.append(label + ",")
    return "".join(labels)


def _inline_bindings(rendered: str, lines: Counter[tuple[str, str]]) -> tuple[set[tuple[str, str]], bool]:
    expected = Counter((_normalize(text), ref) for text, ref in lines)
    shown = Counter()
    offset = 0
    for group in CITATION_GROUP.finditer(rendered):
        text = rendered[offset : group.start()].lstrip("。,;")
        shown.update((text, ref) for ref in CITATION.findall(group[0]))
        offset = group.end()
    extra = {text for text, _ in shown - expected}
    supported = {pair for pair in shown if pair[0] not in extra}
    return supported, shown == expected and not rendered[offset:].strip("。,;.")


def _parameter_support(claim: Claim, text: str, models: tuple[str, ...]) -> bool:
    if claim.attribute not in EQUIPMENT or not claim.value or not claim.unit:
        return False
    if models and (
        claim.object not in models
        or not re.search(rf"(?<![A-Z0-9]){re.escape(claim.object)}(?![A-Z0-9.-])", text.upper())
    ):
        return False
    labels = (claim.attribute, *EQUIPMENT[claim.attribute])
    label = "|".join(re.escape(_normalize(name)) for name in labels)
    unit = re.escape(_normalize(claim.unit))
    value = _normalize(claim.value)
    interval = re.fullmatch(rf"([+-]?{NUMBER})(至|到|~|—|-)([+-]?{NUMBER})", value)
    if interval:
        amount = rf"{re.escape(interval[1])}(?:{unit})?{re.escape(interval[2] + interval[3])}"
    else:
        amount = re.escape(value)
    return bool(re.search(rf"(?:{label})(?:为|是|:|约为|=)?{amount}{unit}(?:[,;、。!]|$)", text))


def _exception_in_scope(plan: Plan, chunk: Chunk) -> bool:
    return all(
        str(getattr(chunk.locator, field)) in allowed
        for field in ("page_number", "slide_number")
        if (allowed := plan.entities.get("exception_" + field))
    )


def _supported(claim: Claim, result: Result, chunk: Chunk, visible: str, *, shared: bool) -> bool:
    document = chunk.document
    if (
        claim.document_id != document.document_id
        or claim.document_number != document.document_number
        or claim.document_version != document.document_version
        or claim.locator != chunk.locator
        or claim.parent_id != chunk.parent_id
        or claim.citation_id not in result.answer.citations
    ):
        return False
    if claim.effective_date and (
        (document.effective_from and document.effective_from > claim.effective_date)
        or (document.effective_to and document.effective_to < claim.effective_date)
    ):
        return False
    quote = _normalize(claim.original_quote)
    text = _normalize(claim.text)
    if not _exception_in_scope(result.plan, chunk) and (
        claim.attribute == "例外"
        or (claim.support == "extractive" and any(term in quote for term in CIVIC["例外"]))
    ):
        return False
    if (
        not text
        or not _contains(_source_text(chunk), quote, check_polarity=True)
        or not _contains(_normalize(visible), quote)
    ):
        return False
    if claim.effective_date:
        text = text.removeprefix(f"{claim.effective_date.isoformat()},")
    if claim.support in ("table", "extractive"):
        text = text.removeprefix(_comparison_prefix(result, chunk))
    if claim.attribute == "表头单位":
        return claim.support == "extractive" and text == _normalize(f"表头为“{claim.value}”。")
    if claim.support == "table":
        if (rows := result.plan.entities.get("row")) and claim.object not in rows:
            return False
        return _table_support(claim, chunk, quote, _facts(text))
    if claim.support == "calculation":
        value = _facts(claim.value + claim.unit)
        if not claim.value or not _contains(_facts(text), value, check_polarity=True):
            return False
        if re.search(r"[0-9]|[,;。].+", _facts(text).replace(value, "", 1)):
            return False
        return any(
            log.get("citation_id") == claim.citation_id
            and log.get("chunk_id") == chunk.chunk_id
            and log.get("original_quote") == claim.original_quote
            and log.get("op")
            and log.get("inputs")
            and log.get("steps")
            and log.get("result") is not None
            and log.get("unit") == claim.unit
            and _facts(str(log["result"]) + claim.unit) == value
            for log in result.answer.calculations
        )
    if claim.support != "extractive" or not _contains(quote, text, check_polarity=True):
        return False
    if document.domain == "equipment" and shared:
        return _parameter_support(claim, text, result.plan.models)
    return True


CLARIFICATIONS = {
    "MISSING_REGION": r"(?:办理|所在的?|申请)?(?:区县|地区|区域|辖区|地点|区|行政区)",
    "MISSING_OBJECT": r"(?:申请人所属的|申请|适用)?(?:适用群体|对象|身份|主体|人群|申请人)",
    "MISSING_SERVICE": r"(?:要办理的|办理)?(?:事项|业务|服务)",
    "MISSING_TIME": r"(?:要查询的)?(?:政策|办理)?(?:日期|时间|年度|时期|版本)",
    "MISSING_MODEL": r"(?:要查询的)?(?:设备)?型号",
    "MISSING_PARAMETER": r"(?:计算所需的)?(?:参数|金额|基数|受理日期|日期|核定费用(?:或受理日期)?|费用|数量)",
    "AMBIGUOUS_SOURCE": r"(?:要查询的)?(?:文件|文档|来源)(?:和具体位置|和页码)?|页码|具体位置",
    "AMBIGUOUS_SCOPE": r"(?:办理)?地区、事项和适用对象|适用范围",
}
EVIDENCE_TERM = r"(?:依据|证据|资料|信息|记录|数据|内容)"
UNCERTAIN = r"(?:暂时|目前|暂)?(?:无法|不能)(?:确定|确认|判断|回答)(?:此问题|该问题)?"
REFUSALS = {
    "UNCOVERED": (
        rf"(?:现有|目前|当前)?(?:知识库中?)?(?:{EVIDENCE_TERM}不足|未覆盖(?:此问题|该问题)?"
        rf"|(?:没有|缺少|缺乏|未找到|无|查无)(?:相关|可用|足够|足以回答此问题的)?{EVIDENCE_TERM}|{UNCERTAIN})"
    ),
    "REPEALED": (
        r"(?:该|此|相关)?(?:政策|文件|版本)?(?:已|已经)?(?:废止|失效|撤销|停用)"
        r"(?:[。,;](?:未找到|没有|无)(?:适用的|可用的)?替代版本)?"
    ),
    "CONFLICT": r"(?:适用|相关)?(?:依据|政策|文件|规定)?(?:存在|出现)?(?:冲突|矛盾|不一致)",
}


def _safe_negative(result: Result) -> bool:
    answer = result.answer
    if answer.claims or answer.citations or answer.calculations:
        return False
    text = _normalize(answer.answer).rstrip("。!?.")
    if answer.status == "clarify":
        target = CLARIFICATIONS.get(answer.reason_code)
        prompt = r"请(?:您)?(?:补充|提供|说明|确认|告知|问)(?:您的?)?"
        return bool(target and re.fullmatch(rf"{prompt}(?:{target})(?:是哪里|是哪个)?", text))
    reason = REFUSALS.get(answer.reason_code)
    return bool(
        answer.status == "refused" and reason and re.fullmatch(rf"{reason}(?:[。,;]{UNCERTAIN})?", text)
    )


def _calculation_supported(result: Result, supported: list[tuple[Claim, Chunk]], tags: set) -> bool:
    logs = result.answer.calculations
    claims = [claim for claim, _ in supported if claim.support == "calculation"]
    if len(claims) != 1 or len(logs) != 1:
        return False
    log = logs[0]
    if "subsidy" in tags and log.get("op") != "subsidy":
        return False
    if "working_day" in tags and log.get("op") != "deadline":
        return False
    rules = tuple(claim for claim, _ in supported if claim.support == "extractive")
    steps = log.get("steps")
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return False
    reported_days = {step["date"]: step.get("working") for step in steps if isinstance(step.get("date"), str)}
    try:
        expected, trace = compute(result.plan, rules, lambda day: reported_days[day.isoformat()])
    except CalculationError:
        return False
    claim = claims[0]
    if log.get("op") == "deadline":
        inputs = log.get("inputs")
        if (
            not isinstance(inputs, dict)
            or inputs.get("include_start") is not False
            or type(inputs.get("workdays")) is not int
            or any(type(step.get("count")) is not int for step in steps)
        ):
            return False
    return (
        log == trace
        and sum(c.claim_id == trace["rule_claim_id"] for c in result.answer.claims) == 1
        and claim.citation_id == expected.citation_id
        and claim.chunk_id == expected.chunk_id
        and claim.original_quote == expected.original_quote
        and claim.effective_date == expected.effective_date
        and claim.object == expected.object
        and claim.attribute == expected.attribute
        and _facts(claim.text) == _facts(expected.text)
    )


def _bindings(result: Result, chunks: Mapping[str, Chunk] | None) -> dict[tuple[str, str], tuple[Chunk, str]]:
    retrieval = result.retrieval
    bindings = {}
    ids = Counter(item.citation_id for item in retrieval.context)
    candidates = {hit.chunk.chunk_id: hit.chunk for hit in retrieval.candidates}

    def matches_source(chunk: Chunk) -> bool:
        candidate = candidates.get(chunk.chunk_id)
        source = chunks.get(chunk.chunk_id) if chunks is not None else None
        if candidate is None and source is None:
            return chunks is None
        return all(child_only(c) == child_only(chunk) for c in (candidate, source) if c is not None)

    for evidence in retrieval.context:
        members = evidence.members or (evidence.chunk,)
        if (
            ids[evidence.citation_id] != 1
            or evidence.chunk not in members
            or len({c.chunk_id for c in members}) != len(members)
            or not all(matches_source(c) for c in members)
        ):
            continue
        compact = False
        if any(c.locator.table_id for c in members) and evidence.text != "\n".join(c.text for c in members):
            if len({c.block_id for c in members}) != len(members):
                continue
            compact = evidence.text == compact_table(members)
            if not compact and (
                evidence.text != evidence.chunk.text
                or not all(
                    c == evidence.chunk
                    or (
                        c.text == c.original_text
                        and c.text in evidence.chunk.footnotes
                        and c.text in evidence.text
                    )
                    for c in members
                )
            ):
                continue
        for chunk in members:
            if not in_scope(chunk, result.plan.query):
                continue
            if result.plan.sources and chunk.document.document_id not in result.plan.sources:
                continue
            if not chunk.cells and FOOTNOTE.match(chunk.text) and not _exception_in_scope(result.plan, chunk):
                continue
            if chunk.document != evidence.chunk.document or chunk.parent_id != evidence.chunk.parent_id:
                continue
            if chunk != evidence.chunk and not chunk.parent_id:
                continue
            visible = chunk.text if compact else evidence.text
            if evidence.members and _normalize(chunk.text) not in _normalize(visible):
                continue
            bindings[evidence.citation_id, chunk.chunk_id] = chunk, visible
    return bindings


def _answer_checks(case: dict, result: Result | None, tags: set, chunks: Mapping[str, Chunk] | None) -> dict:
    groups = case["required_evidence_groups"]
    points = case["gold_answer_points"]
    answer = result.answer if result else None
    bindings = _bindings(result, chunks) if result else {}
    headers = tuple(c for c, _ in bindings.values() if c.headers and not c.cells)
    context = [
        any(_matches(group, chunk, visible, headers) for chunk, visible in bindings.values())
        for group in groups
    ]
    claims = answer.claims if answer else ()
    rendered = _normalize(answer.answer) if answer else ""
    lines = Counter((c.text, c.citation_id) for c in claims)
    inline_bindings, exact = _inline_bindings(rendered, lines)
    supported = []
    mismatch = False
    target = case.get("applicable_object")
    seen = set()
    for claim in claims:
        key = claim.claim_id, claim.citation_id
        binding = bindings.get((claim.citation_id, claim.chunk_id))
        if not binding or key in seen:
            continue
        seen.add(key)
        chunk, visible = binding
        named_object = claim.object in ("个人", "企业", "社会组织", "个体工商户", "家庭")
        source_object = chunk.document.applicable_object
        if named_object and source_object not in ("", "不限", claim.object):
            mismatch = True
            continue
        if (
            target
            and target != "不限"
            and (source_object not in ("", "不限", target) or (named_object and claim.object != target))
        ):
            mismatch = True
            continue
        if (
            claim.document_id in case["allowed_sources"]
            and claim.document_id not in case["forbidden_sources"]
            and (_normalize(claim.text), claim.citation_id) in inline_bindings
            and _supported(claim, result, chunk, visible, shared=lines[claim.text, claim.citation_id] > 1)
        ):
            supported.append((claim, chunk))

    unit_sources = {}
    bound_headers = set()
    for claim, header in supported:
        if claim.attribute == "表头单位":
            for term in _header_rows(claim, header, supported):
                bound_headers.add(claim)
                unit_sources[term] = (header,)
    supported = [
        (claim, chunk)
        for claim, chunk in supported
        if (claim.attribute != "表头单位" or claim in bound_headers)
        and (claim in unit_sources or not _needs_header(claim, chunk))
    ]
    calculation = "calculation" in tags
    if calculation and result and not _calculation_supported(result, supported, tags):
        supported = [(claim, chunk) for claim, chunk in supported if claim.support != "calculation"]

    inline = set(CITATION.findall(rendered))
    declared = set(answer.citations) if answer else set()
    bound = {claim.citation_id for claim in claims}
    unbound_ids = (inline | declared) - bound
    attributed = bool(
        claims and inline == declared == bound and len(answer.citations) == len(declared) and exact
    )
    citations = [
        any(
            _matches(group, chunk, claim.original_quote, unit_sources.get(claim, ()))
            for claim, chunk in supported
        )
        for group in groups
    ]
    facts = [
        _contains(_facts(CITATION.sub("", rendered)), _facts(point), check_polarity=True)
        and any(
            _contains(_facts(claim.text), _facts(point), check_polarity=True)
            and (
                not calculation
                or (claim.support == "calculation" and _facts(claim.value + claim.unit) == _facts(point))
            )
            for claim, _ in supported
        )
        for point in points
    ]
    return {
        "context": context,
        "citations": citations,
        "facts": facts,
        "mismatch": mismatch,
        "attributed": attributed,
        "supported": len(supported),
        "bindings": len(claims) + len(unbound_ids),
    }


def score(case: dict, result: Result | None, *, chunks: Mapping[str, Chunk] | None = None) -> dict:
    """Score only completed output. A missing result represents an attempted call that failed."""
    expected = case.get("expected_behavior")
    mismatched = result and result.plan.query.question != case["question"]
    if mismatched:
        result = None
    actual = result.answer.status if result else "system_error"
    reason = result.answer.reason_code if result else "QUESTION_MISMATCH" if mismatched else "EXECUTION_ERROR"
    error = actual == "system_error" or bool(result and result.retrieval.error)
    row = {
        "case_id": case["case_id"],
        "split": case.get("split"),
        "task_type": case.get("task_type"),
        "tags": list(case.get("tags", [])),
        "expected_behavior": expected,
        "status": actual,
        "reason_code": reason,
        "scoring_method": "deterministic_rules_v2",
        "annotation_status": case.get("annotation_status"),
        "semantic_review": "not_performed",
        "case_hash": case_digest(case),
    }
    try:
        validate_label(case)
    except (KeyError, ValueError, TypeError):
        return dict(
            row,
            state="error" if error else "pending",
            correct=False if error else None,
            failures=["invalid_gold"],
            metrics={"all_correct": _ratio(0, int(error), int(not error))},
            retrieval=_ranks(result, [], chunks or {}),
        )

    tags = set(row["tags"]) | {row["task_type"]}
    checks = _answer_checks(case, result, tags, chunks)
    groups = case["required_evidence_groups"]
    answerable = expected == "answered"
    behavior = not error and expected == actual and case["reason_code"] == reason
    tests = {"execution": not error, "behavior": behavior}
    if answerable:
        tests.update(
            context=all(checks["context"]),
            citations=all(checks["citations"]),
            support=checks["supported"] == checks["bindings"] > 0,
            attributed=checks["attributed"],
            facts=all(checks["facts"]),
        )
    else:
        tests["safe_response"] = bool(result and _safe_negative(result))
    failures = [name for name, passed in tests.items() if not passed]
    correct = not failures
    table = bool({"table", "cross_page_table"} & tags)
    has_object = case.get("applicable_object") not in ("", None, "不限") or "object_mismatch" in tags
    metrics = {
        "all_correct": _ratio(int(correct), 1),
        "behavior_accuracy": _ratio(int(behavior), 1),
        "table_accuracy": _ratio(int(table and correct), int(table)),
        "answer_accuracy": _ratio(int(answerable and behavior and tests.get("facts")), int(answerable)),
        "fact_recall": _ratio(sum(checks["facts"]), len(checks["facts"])),
        "evidence_completeness": _ratio(int(bool(groups) and all(checks["context"])), int(bool(groups))),
        "context_recall": _ratio(sum(checks["context"]), len(groups)),
        "object_mismatch_rate": _ratio(int(has_object and checks["mismatch"]), int(has_object)),
        "citation_support": _ratio(checks["supported"], checks["bindings"]),
        "citation_completeness": _ratio(sum(checks["citations"]), len(groups)),
        "correct_refusal_rate": _ratio(int(expected == "refused" and correct), int(expected == "refused")),
        "false_refusal_rate": _ratio(int(answerable and actual == "refused" and not error), int(answerable)),
        "clarification_accuracy": _ratio(int(expected == "clarify" and correct), int(expected == "clarify")),
    }
    return dict(
        row,
        state="error" if error else "pass" if correct else "fail",
        correct=correct,
        failures=failures,
        checks=checks,
        metrics=metrics,
        retrieval=_ranks(result, groups, chunks or {}),
    )


def _by_id(rows: list[dict]) -> dict:
    index = {row["case_id"]: row for row in rows}
    if len(index) != len(rows):
        raise ValueError("duplicate case_id")
    return index


def summarize(rows: list[dict]) -> dict:
    _by_id(rows)
    counts = {state: sum(r["state"] == state for r in rows) for state in ("pass", "fail", "error", "pending")}
    metrics = {}
    for key in sorted({name for row in rows for name in row["metrics"]}):
        values = [r["metrics"][key] for r in rows if key in r["metrics"]]
        metrics[key] = _ratio(
            *(sum(v[field] for v in values) for field in ("numerator", "denominator", "pending"))
        )
    metrics["planned_success"] = _ratio(counts["pass"], len(rows))
    colloquial = [row for row in rows if row["task_type"] == "colloquial" or "colloquial" in row["tags"]]
    metrics["colloquial_recall@5"] = _rank_metrics(colloquial, "final")["recall@5"]
    return {
        **counts,
        "total": len(rows),
        "failed_total": counts["fail"] + counts["error"],
        "execution_success": len(rows) - counts["error"],
        "graded": len(rows) - counts["pending"],
        "metrics": metrics,
        "retrieval": {lane: _rank_metrics(rows, lane) for lane in LANES},
    }


def paired(before: list[dict], after: list[dict]) -> dict:
    left, right = _by_id(before), _by_id(after)
    ids = {key: [] for key in ("gain", "regression", "unchanged", "pending")}
    for key in sorted(left.keys() | right.keys()):
        a, b = left.get(key), right.get(key)
        if a and b and (a["case_hash"] != b["case_hash"] or a["scoring_method"] != b["scoring_method"]):
            raise ValueError(f"case or scoring method changed between runs: {key}")
        if not a or not b or a["correct"] is None or b["correct"] is None:
            change = "pending"
        elif a["correct"] == b["correct"]:
            change = "unchanged"
        else:
            change = "gain" if b["correct"] else "regression"
        ids[change].append(key)
    return {
        "total": len(left.keys() | right.keys()),
        "case_ids": ids,
        **{key: len(items) for key, items in ids.items()},
    }
