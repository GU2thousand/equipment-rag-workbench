"""Closed rule grammar. All amounts and dates come from the request and quoted rules."""

import re
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..ledger import calculate
from ..source_claims import normalized
from .models import Claim, Plan

Calendar = Mapping[date, bool] | Callable[[date], bool]

_MONEY = r"\d{1,12}(?:\.\d{1,2})?"
_BASE = r"核定(?:费用|金额|支出|成本)"
_SUBSIDY = re.compile(
    rf"(?:补贴|补助)(?:金额)?按(?P<base>{_BASE})的?(?P<percent>\d{{1,3}}(?:\.\d{{1,4}})?)%计算,"
    rf"(?:最高|上限为|封顶)(?:不超过)?(?P<cap>{_MONEY})元,按?四舍五入保留(?:两|二|2)位小数[。.]?"
)
_DEADLINE = re.compile(
    r"受理后(?P<days>\d{1,3})个?工作日(?:内)?办结,受理(?:当)?日不计入[。.]?"
)
_DATE = r"(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})日?"
_EXCLUDED = re.compile(r"(?:注:)?([^,:。]{2,40}?)(?:不予受理|不予补贴|不享受补贴|不得申请)")


class CalculationError(ValueError):
    """A missing input is a clarification. An unreliable rule or calendar is a refusal."""


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", normalized(value))


def _amount(question: str, base: str) -> str:
    question = re.sub(r"(?<![\d,])\d{1,3}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", ""), question)
    matches = re.findall(rf"{base}(?:为|是|共|计|:)?(?:人民币)?({_MONEY})元", question)
    if (len(matches) != 1 or len(re.findall(r"\d(?:万)?元", question)) != 1
            or re.search(r"估算|左右|上下|至少|至多|超过|约为|大概|约\d", question)):
        raise CalculationError("MISSING_PARAMETER")
    return matches[0]


def _accepted_on(plan: Plan, question: str) -> date:
    matches = re.findall(
        rf"受理(?:日期?|时间)?(?:为|是|:|于|在)?{_DATE}|{_DATE}(?=(?:正式|被|已)?受理)", question
    )
    if len(matches) != 1:
        raise CalculationError("MISSING_PARAMETER")
    try:
        day = date(*(int(n) for n in matches[0] if n))
    except ValueError:
        raise CalculationError("MISSING_PARAMETER") from None
    if plan.entities.get("accepted_on", (day.isoformat(),)) != (day.isoformat(),):
        raise CalculationError("MISSING_PARAMETER")
    return day


def _subsidy(question: str, rule: re.Match) -> dict:
    amount = _amount(question, rule["base"])
    percent, cap = rule["percent"], rule["cap"]
    if not 0 <= Decimal(percent) <= 100:
        raise CalculationError("UNCOVERED")
    rate, _ = calculate("div", {"a": percent, "b": 100})
    product, _ = calculate("mul", {"a": amount, "b": rate})
    limited = min(Decimal(product), Decimal(cap))
    result = str(limited.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return {
        "op": "subsidy",
        "inputs": {"base": rule["base"], "amount": amount, "unit": "元", "percent": percent, "cap": cap},
        "steps": [
            {"op": "div", "result": rate},
            {"op": "mul", "result": product},
            {"op": "min", "result": str(limited)},
            {"op": "round_half_up", "digits": 2, "result": result},
        ],
        "result": result,
        "unit": "元",
    }


def _deadline(start: date, days: int, calendar: Calendar | None) -> dict:
    if calendar is None or not 1 <= days <= 366:
        raise CalculationError("CALENDAR_UNAVAILABLE")
    steps = []
    day, count = start, 0
    while count < days:
        if len(steps) >= 730 or day == date.max:
            raise CalculationError("CALENDAR_UNAVAILABLE")
        day += timedelta(days=1)
        try:
            working = calendar(day) if callable(calendar) else calendar.get(day)
        except KeyError:
            working = None
        if type(working) is not bool:
            raise CalculationError("CALENDAR_UNAVAILABLE")
        count += int(working)
        steps.append({"date": day.isoformat(), "working": working, "count": count})
    return {
        "op": "deadline",
        "inputs": {"accepted_on": start.isoformat(), "workdays": days, "include_start": False},
        "steps": steps,
        "result": day.isoformat(),
        "unit": "",
    }


def compute(plan: Plan, claims: tuple[Claim, ...], calendar: Calendar | None) -> tuple[Claim, dict]:
    """Compute one requested result. Replay this with authoritative inputs on verification."""
    question = _compact(plan.query.question)
    for claim in claims:
        exclusion = _EXCLUDED.match(_compact(claim.original_quote))
        if exclusion and exclusion[1] in question:
            raise CalculationError("UNCOVERED")
    topic = question
    if "deadline" in plan.intents and plan.query.service_item:
        topic = question.replace(_compact(plan.query.service_item), "")
    subsidy = "subsidy" in plan.intents or "补贴" in topic or "补助" in topic
    deadline = "deadline" in plan.intents or ("受理" in question and not subsidy)
    if subsidy == deadline or plan.query.compare_dates:
        raise CalculationError("UNCOVERED")
    pattern = _SUBSIDY if subsidy else _DEADLINE
    rules = [
        (claim, match)
        for claim in claims
        if claim.support == "extractive" and (match := pattern.fullmatch(_compact(claim.original_quote)))
    ]
    if not rules:
        raise CalculationError("UNCOVERED")
    if len({rule.group() for _, rule in rules}) != 1:
        raise CalculationError("CONFLICT")
    source, rule = rules[0]
    if subsidy:
        trace = _subsidy(question, rule)
        field = "补贴金额"
    else:
        trace = _deadline(_accepted_on(plan, question), int(rule["days"]), calendar)
        field = "办结日期"
    trace.update(
        input_source="question",
        rule_claim_id=source.claim_id,
        citation_id=source.citation_id,
        document_id=source.document_id,
        document_version=source.document_version,
        chunk_id=source.chunk_id,
        original_quote=source.original_quote,
    )
    result = source.model_copy(update={
        "claim_id": f"calc-{source.claim_id}",
        "attribute": field,
        "value": trace["result"],
        "unit": trace["unit"],
        "text": f"{field}为{trace['result']}{trace['unit']}。",
        "support": "calculation",
    })
    return result, trace
