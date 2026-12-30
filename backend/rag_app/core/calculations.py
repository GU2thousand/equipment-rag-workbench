"""Closed rule grammar. All amounts and dates come from the request and quoted rules."""

import operator
import re
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..ledger import calculate
from ..source_claims import normalized
from .dictionaries import OBJECTS, aliases, payment_field
from .models import Claim, Plan

Calendar = Mapping[date, bool] | Callable[[date], bool]

_MONEY = r"\d{1,12}(?:\.\d{1,2})?"
_BASE = r"核定(?:费用|金额|支出|成本)"
_INEXACT = re.compile(
    r"估算|左右|上下|至少|至多|超过|约为|大概|约\d|以[上下内外]|"
    r"元(?:起|至|到|或|多|余|不等|[~—/+\-*])"
)
_RATE = rf"(?:补贴|补助)(?:金额)?按(?P<base>{_BASE})的?(?P<percent>\d{{1,3}}(?:\.\d{{1,4}})?)%计算"
_SUBSIDY = re.compile(
    rf"{_RATE},(?:最高|上限为|封顶)(?:不超过)?(?P<cap>{_MONEY})元,按?四舍五入保留(?:两|二|2)位小数[。.]?"
)
_DEADLINE = re.compile(
    r"受理后(?P<days>\d{1,3})个?工作日(?:内)?办结,受理(?:当)?日不计入[。.]?"
)
_DATE = r"(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})日?"
_PERIOD = re.compile(
    rf"(?:(?:本|该|以下)?(?:补贴|补助|办法|政策))?(?:仅?适用于|有效期为)?自?{_DATE}"
    rf"(?:起?[至到]{_DATE}(?:止|期间)?|起?(?:执行|施行|实施|生效)|起)"
)
_DENIED = r"(?:不予受理|不予补贴|不予补助|不享受补贴|不得申请)"
_COMPARISONS = {
    "低于": operator.lt, "小于": operator.lt, "未满": operator.lt, "不足": operator.lt,
    "不超过": operator.le, "不高于": operator.le, "不大于": operator.le,
    "超过": operator.gt, "高于": operator.gt, "大于": operator.gt,
    "不低于": operator.ge, "不少于": operator.ge, "满": operator.ge, "达到": operator.ge,
}
_THRESHOLD = re.compile(
    rf"(?P<base>{_BASE})(?P<required>须|需|必须|应当)?(?P<op>{'|'.join(_COMPARISONS)})"
    rf"(?P<limit>{_MONEY})元(?:的|者)?,?(?P<denied>{_DENIED})?"
)
_APPLICANTS = aliases(OBJECTS)
_SUBJECT = "|".join(map(re.escape, sorted(_APPLICANTS, key=len, reverse=True)))
_REQUIRED_APPLICANT = r"(?:申请|申报)(?:人|主体)(?:须|应当?|必须|需要?|限于?)"
APPLICANT_TERM = re.compile(
    rf"仅适用于|{_REQUIRED_APPLICANT}|适用对象[:为是]|^限(?:为|于)?(?:{_SUBJECT})"
)
_NOTICE_NUMBER = r"(?:文号:)?[\u3400-\u9fffA-Za-z]{1,16}(?:〔\d{4}〕|\[\d{4}\]|\(\d{4}\))?\d+号"
_HEADER = re.compile(
    r"(?:《?[\u3400-\u9fff]{1,64}(?:办法|细则|指南|规定|公告|通知|须知|政策|方案)》?[,;|]?)?"
    rf"(?:{_NOTICE_NUMBER}[,;|]?)?适用对象[:为是](?P<subject>{_SUBJECT}|不限)(?:[,;|]{_NOTICE_NUMBER})?[,;|]?"
)
_ONLY = re.compile(
    rf"(?:(?:本|该)?(?:补贴|补助))?(?:仅限于?|只限于?|限于?|仅适用于|适用对象[:为]|{_REQUIRED_APPLICANT}[为是]?)"
    rf"({_SUBJECT})(?:申请|申领)?"
)
_EXCLUDED = re.compile(rf"({_SUBJECT})(?:申请)?(?:{_DENIED}|除外|不适用(?:本补贴|本补助)?)")
_NOTE = re.compile(r"注:([\u3400-\u9fff]{2,40})不予受理")


class CalculationError(ValueError):
    """A missing input is a clarification. An unreliable rule or calendar is a refusal."""


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", normalized(value))


def _amount(question: str, base: str) -> str:
    question = re.sub(r"(?<![\d,])\d{1,3}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", ""), question)
    matches = re.findall(rf"{base}(?:为|是|共|计|:)?(?:人民币)?({_MONEY})元", question)
    if (len(matches) != 1 or len(re.findall(r"\d(?:万)?元", question)) != 1
            or re.search(rf"(?:非|未|没有|不(?:是|属于|按)?){base}", question)
            or _INEXACT.search(question)):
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


def _applicant(plan: Plan) -> str:
    query = plan.query
    text = re.sub("《[^》]+》", "", _compact(query.question)).replace(_compact(query.service_item), "")
    if re.search(rf"(?:非|不是|不属于)(?:{_SUBJECT})", text):
        raise CalculationError("MISSING_OBJECT")
    names = {*plan.entities.get("applicable_object", ()), query.applicable_object, *re.findall(_SUBJECT, text)}
    subjects = {_APPLICANTS.get(name, name) for name in names if name and name != "不限"}
    if len(subjects) != 1:
        raise CalculationError("MISSING_OBJECT")
    return subjects.pop()


def _in_period(day: date | None, period: re.Match) -> bool:
    try:
        start = date(*map(int, period.groups()[:3]))
        end = date(*map(int, period.groups()[3:])) if period[4] else date.max
    except ValueError:
        return False
    return day is not None and start <= day <= end


def _rule_text(plan: Plan, claim: Claim) -> str:
    text = _compact(claim.original_quote).rstrip("。.")
    if claim.support != "extractive" or "适用对象" not in text:
        return text
    if claim.object:
        text = text.removeprefix(f"办理事项:{_compact(claim.object)}").lstrip(",;|")
    if not (header := _HEADER.match(text)):
        raise CalculationError("UNCOVERED")
    subject = header["subject"]
    if subject != "不限" and _applicant(plan) != _APPLICANTS[subject]:
        raise CalculationError("UNCOVERED")
    text = text[header.end():]
    if period := _PERIOD.match(text):
        if not _in_period(plan.query.as_of or claim.effective_date, period):
            raise CalculationError("UNCOVERED")
        text = text[period.end():].lstrip(",;|")
    if text and not (_SUBSIDY.fullmatch(text) or _DEADLINE.fullmatch(text)):
        raise CalculationError("UNCOVERED")
    return text


def check_applicant(plan: Plan, text: str) -> bool:
    only, excluded = _ONLY.fullmatch(text), _EXCLUDED.fullmatch(text)
    if not (only or excluded):
        return False
    applicant = _applicant(plan)
    if (only and applicant != _APPLICANTS[only[1]]) or (excluded and applicant == _APPLICANTS[excluded[1]]):
        raise CalculationError("UNCOVERED")
    return True


def _check_conditions(plan: Plan, terms: list[tuple[Claim, str]], rule: re.Match, amount: str | None) -> None:
    for claim, text in terms:
        if claim.support == "extractive" and (_SUBSIDY.fullmatch(text) or _DEADLINE.fullmatch(text)):
            continue
        if amount is not None and claim.support == "extractive" and claim.attribute == payment_field(text):
            continue
        if claim.attribute == "表头单位" or (claim.support == "table" and claim.attribute == "办理时限"):
            continue
        note = _NOTE.fullmatch(text)
        if note and not re.search(rf"{_SUBJECT}|核定|低于|不足|未满|超过|限于", note[1]):
            if note[1] in _compact(plan.query.question):
                raise CalculationError("UNCOVERED")
            continue
        text = text.removeprefix("注:")
        if period := _PERIOD.fullmatch(text):
            if not _in_period(plan.query.as_of or claim.effective_date, period):
                raise CalculationError("UNCOVERED")
            continue
        if check_applicant(plan, text):
            continue
        if amount is not None and (threshold := _THRESHOLD.fullmatch(text)):
            denied = bool(threshold["denied"])
            if threshold["base"] != rule["base"] or denied == bool(threshold["required"]):
                raise CalculationError("UNCOVERED")
            compare = _COMPARISONS[threshold["op"]]
            if compare(Decimal(amount), Decimal(threshold["limit"])) == denied:
                raise CalculationError("UNCOVERED")
            continue
        if (amount is not None and (rate := re.fullmatch(_RATE, text))
                and Decimal(rate["percent"]) != Decimal(rule["percent"])):
            raise CalculationError("CONFLICT")
        raise CalculationError("UNCOVERED")


def _subsidy(amount: str, rule: re.Match) -> dict:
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
    topic = question
    if "deadline" in plan.intents and plan.query.service_item:
        topic = question.replace(_compact(plan.query.service_item), "")
    subsidy = "subsidy" in plan.intents or (
        ("deadline" not in plan.intents or "补贴" in plan.required or "元" in topic)
        and ("补贴" in topic or "补助" in topic)
    )
    deadline = "deadline" in plan.intents or ("受理" in question and not subsidy)
    if subsidy == deadline or plan.query.compare_dates:
        raise CalculationError("UNCOVERED")
    pattern = _SUBSIDY if subsidy else _DEADLINE
    terms = [(c, text) for c in claims if (text := _rule_text(plan, c))]
    rules = [
        (claim, match)
        for claim, text in terms
        if claim.support == "extractive" and (match := pattern.fullmatch(text))
    ]
    if not rules:
        raise CalculationError("UNCOVERED")
    if len({rule.group() for _, rule in rules}) != 1:
        raise CalculationError("CONFLICT")
    source, rule = rules[0]
    amount = _amount(question, rule["base"]) if subsidy else None
    _check_conditions(plan, terms, rule, amount)
    if amount is not None:
        trace = _subsidy(amount, rule)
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
