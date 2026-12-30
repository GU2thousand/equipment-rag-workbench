"""Local extractive generation with source-level and answer-level checks."""

import json
import re
from collections.abc import Callable, Iterator
from datetime import date
from itertools import product
from time import monotonic

from ..source_claims import normalized
from .calculations import APPLICANT_TERM, CalculationError, Calendar, check_applicant, compute
from .claims import (
    EQUIPMENT_UNITS,
    Origin,
    attributes,
    equipment_subjects,
    extension_allowed,
    facts,
    measurement_key,
    origins,
    same_device,
    supported,
    with_unit_headers,
)
from .dictionaries import (
    ATTRIBUTES,
    BIGRAM,
    CIVIC_TOPICS,
    OBJECTS,
    PAYMENT_FIELDS,
    ROWS,
    aliases,
    payment_body,
    payment_field,
)
from .eligibility import valid_on
from .equipment import filing_claims, topic_claims
from .models import Answer, Chunk, Claim, Document, Evidence, Options, Plan
from .procedures import (
    OPERATING,
    PROHIBITION,
    RECORDS,
    missing_records,
    prohibits_running_for_records,
)
from .provider import StreamAdapter
from .query import asks_subsidy_rule, equipment_request

SemanticVerifier = Callable[[Claim, Chunk, Plan], bool]

_CLARIFICATIONS = {
    "MISSING_REGION": "请补充办理区县。",
    "MISSING_SERVICE": "请补充要办理的事项。",
    "MISSING_OBJECT": "请补充申请人所属的适用群体。",
    "MISSING_MODEL": "请补充要查询的设备型号。",
    "MISSING_TIME": "请补充要查询的政策日期。",
    "MISSING_PARAMETER": "请补充计算所需的核定费用或受理日期。",
    "AMBIGUOUS_SOURCE": "请确认要查询的文件和具体位置。",
    "AMBIGUOUS_SCOPE": "请确认办理日期、地区、事项和适用对象。",
}
_REFUSALS = {
    "UNCOVERED": "知识库缺少足以回答此问题的依据。",
    "REPEALED": "该版本已失效，未找到适用的替代版本。",
    "CONFLICT": "适用依据存在冲突，暂时无法确定。",
    "CALENDAR_UNAVAILABLE": "缺少完整的工作日历，无法确定办结日期。",
    "UNSUPPORTED": "当前证据无法支持完整结论。",
}
_ERRORS = {
    "GENERATION_FAILED": "生成服务异常，请稍后重试。",
    "GENERATION_TIMEOUT": "生成超时，请稍后重试。",
    "VERIFICATION_FAILED": "核验服务异常，请稍后重试。",
}
_HAZARD = re.compile(
    r"异常|危险|故障|事故|安全|应急|冒烟|起火|漏电|焦味|烧焦|异味|过热|风险|"
    r"(?:报警|警报|告警|预警)(?!器|的?(?:代码|编码|编号|码|记录|日志|截图|单据|回执|报告|清单|序列号))"
)
_PRIORITY = re.compile(r"优先|首先|立即|第一时间|先(?!生)|首要|立刻")
_ACTION = re.compile(r"安全|停止|停机|停用|断电|切断|关闭|隔离|撤离|疏散|远离|保护|关停|断开|报警")
_FOLLOW = re.compile(
    r"(?:随后|然后|接着|之后|最后|再|并|同时|[，,。！；;、\n])[ \t　，,：:]*(?:立即|及时|请|应|须)?"
    r"(?:上报|报修|报告|通知|联系|提交|排查|检修|确认|复核|核对|检查|转交|隔离|疏散|撤离|切断|断电|报警"
    r"|取证|留存|保留|拍照|录像|记录|登记|存档|归档|截图|补证|补录)"
)
_REMOTE_STOP = re.compile(r"(?:停止|中止|终止|暂停|结束|退出|断开).{0,6}远程|远程.{0,6}(?:停止|中止|终止|暂停)")
_NEGATED_STOP = re.compile(r"(?:不得|不要|不可|禁止|无需|不应|不能|勿|不必)(?:立即)?(?:停止|停机|断开|暂停|中止|终止)")
_CONTACT = re.compile(r"联系|联络|通知|报修|上报|拨打|转交|转接|转至|交由")
_NEXT = re.compile(r"随后|再|然后|同时|接着|并|之后")
_RUN_OBJECT = re.compile(rf"{OPERATING.pattern}\s*([\w.-]+)")
_CONDITION_START = r"一旦|当|若|如果|如有|如|在"
_CONDITION = re.compile(rf"^(?:{_CONDITION_START})|(?:时|前|后|下|期间|过程中)$")
_STATE = re.compile(
    rf"{_HAZARD.pattern}|{OPERATING.pattern}|{_ACTION.pattern}|使用|处于|进入|发出|触发|温度|压力|电压|电流"
)
_EVENT_MODIFIERS = re.compile(
    rf"^(?:请问|遇到|{_CONDITION_START})|"
    r"(?:发生|出现|发现|运行|发出|确认|恢复|听到|收到|解除|重新|现场|突然|正常|已经|持续|连续|"
    r"[首再多数]次|[长短]时间|[尚还正仍]?[未在]|的)+$"
)
_DEVICE = re.compile(r"^([\w.-]+?(?:机组|机器|设备|装置|系统|[机泵器阀炉柜扇车舱塔罐箱仪线带]))")
_ROW_FIELDS = {"受理条件", "办理时限", "申请材料"}
_TERMS = {domain: aliases(terms) for domain, terms in ATTRIBUTES.items()}
_CIVIC_REQUEST = re.compile(
    r"如何|哪些|是否|什么|申请|办理|有关|需要|规定|可以|多少|受理|能否|能不能|要求|申报|政策|"
    r"工作日|提交|指南|当前|现在|现行|有效|依据|根据|首次|材料|例外|情况|脚注|第\d+[页张]"
)
_TOPICS = aliases(CIVIC_TOPICS)
_ILLUSTRATION = re.compile(
    r"例如|举例|案例|示例|工单(?:号|编号)?\s*[:：]?\s*[A-Za-z0-9]"
    r"|(?:19|20)\d{2}[-./年]\d{1,2}[-./月]\d{1,2}(?!\d|日?(?:前|后|至|起|施行|生效))"
)
_DAY = r"\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?"
_PERIOD = re.compile(
    rf"(?:自|从)?(?P<start>{_DAY})(?:起?,?[至到~—-](?P<end>{_DAY}|\d{{1,2}}月\d{{1,2}}日)(?:止|期间)?"
    r"|起?(?:执行|施行|实施|生效)|起)"
    rf"|(?:有效期?至|截至|截止至?)(?P<until>{_DAY})"
)
_PERIOD_SUBJECT = re.compile(
    r"(?:(?:本|该|以下)?(?:办法|细则|规定|通知|政策|补贴|补助|标准))?(?:仅?适用于|有效期[:为]?)?"
)
_ADJUSTMENT = re.compile(
    r"(?:暂停|中止|停止)(?:办理|计时|计入|计算|计数)|顺延|重新计时|"
    r"(?:计时|办理|受理|期限|日期)(?:暂停|中止|延期|延长)|"
    r"(?:期间|时间|补正|审核|复核|公示|\d日|[-./]\d{1,2}).{0,12}不予?计(?:入|算在内)|"
    r"不予?计入(?:工作日|办理时限|办理期限)"
)
_PAYMENT_TERM = re.compile(
    r"(?:核定(?:金额|费用|支出|成本)|最低|最高|起付|上限|下限|封顶).{0,14}\d(?:万)?元|"
    r"(?:核定|比例|按|费率).{0,12}\d%|四舍五入|取整|进一法|去尾法|保留.{0,6}(?:小数|位)|"
    r"小数点后|舍去|截尾"
)
_BACKGROUND = re.compile(
    r"^(?:例如|举例|示例|案例|旧版规则|原收费标准|旧标准|历史记录|"
    r"(?:上年度?|去年|往年|历年|历史).{0,12}(?:统计|累计|合计|共计))"
)
_APPLICANTS = aliases(OBJECTS)
_APPLICANT = "|".join(sorted(_APPLICANTS, key=len, reverse=True))
_FEE = re.compile(
    rf"({_APPLICANT})?(?:申请|办理)?(?<!核定)(?:费用|手续费|收费标准)(?:统一)?[:为是]?(?:人民币)?"
    r"(\d+(?:\.\d+)?)(万元|元|块钱)"
)
_DURATION = re.compile(r"(?:时限|办理期限|受理后)[:为是]?(\d+)(个工作日|工作日|自然日|天|小时|分钟)")


def _stop(reason: str) -> Answer:
    if reason in _CLARIFICATIONS:
        return Answer(status="clarify", reason_code=reason, answer=_CLARIFICATIONS[reason])
    if reason in _REFUSALS:
        return Answer(status="refused", reason_code=reason, answer=_REFUSALS[reason])
    if reason not in _ERRORS:
        reason = "GENERATION_FAILED"
    return Answer(status="system_error", reason_code=reason, answer=_ERRORS[reason])


def _render(claims: tuple[Claim, ...]) -> str:
    return "\n".join(dict.fromkeys(f"{c.text} [{c.citation_id}]" for c in claims))


def _safety(plan: Plan) -> bool:
    question = equipment_request(plan)
    return (
        plan.query.domain == "equipment"
        and bool(_HAZARD.search(question))
        and bool(re.search(r"顺序|优先|先做|处理|处置|应急|怎么办|如何|步骤|继续|补|缺|不全|不齐", question))
    )


def _priority(text: str) -> bool:
    return not _NEGATED_STOP.search(text) and bool(
        (_PRIORITY.search(text) and _ACTION.search(text)) or _REMOTE_STOP.search(text)
    )


def _fields(claim: Claim, plan: Plan) -> set[str]:
    if plan.query.domain == "civic" and claim.attribute in PAYMENT_FIELDS:
        return {claim.attribute}
    if claim.locator.table_id and claim.attribute == "例外":
        return {"例外"}
    if claim.support == "table" or (plan.query.domain == "equipment" and claim.attribute in EQUIPMENT_UNITS):
        return {_TERMS[plan.query.domain].get(claim.attribute, claim.attribute)}
    fields = attributes(claim.original_quote, plan)
    if _safety(plan) and _priority(claim.original_quote):
        fields.update(("安全", "故障", "操作步骤"))
    if prohibits_running_for_records(claim.original_quote):
        fields.add("服务材料")
    fields.add(claim.attribute)
    return fields


def _specific_matches(candidates: list[Claim], plan: Plan) -> set[str]:
    question = equipment_request(plan)
    scope = {plan.query.region, plan.query.applicable_object, plan.query.service_item, *plan.models}
    if plan.query.domain == "civic":
        scope.update(aliases(ROWS))
        for key in ("region", "applicable_object", "service_item", "document_name", "document_number", "document_alias"):
            scope.update(plan.entities.get(key, ()))
    for term in sorted(scope, key=lambda term: (-len(term), term)):
        if term:
            question = question.replace(term, " ")
    if plan.query.domain == "equipment":
        acronym = re.fullmatch(
            r"(?:请问\s*)?([A-Za-z]{2,})\s*(?:的?(?:含义|意思|定义)是什么|是什么意思|指什么|代表什么)[？?]?",
            question.strip(),
        )
        if acronym:
            entry = re.compile(
                rf"{acronym[1]}\s*(?:的?(?:含义|意思|定义)[是为]|是指|意为|代表|指的是|指(?![的令示标针南数引导定]))"
                r"\s*(?!未知|不明|暂无|未定|尚未|待定)([\u3400-\u9fffA-Za-z][^。！？?，,；;]+)。?"
            )
            meanings = {
                c.claim_id: match[1] for c in candidates
                if c.support == "extractive" and (match := entry.fullmatch(c.original_quote))
            }
            return set(meanings) if len(set(meanings.values())) == 1 else set()
        return topic_claims(candidates, question, plan)
    topics = {term for phrase, term in _TOPICS.items() if phrase in question}
    terms = set(BIGRAM.findall(_CIVIC_REQUEST.sub(" ", question)))
    matches = {}
    best = {}
    for claim in candidates:
        content = claim.value if claim.support == "table" else claim.original_quote
        if topics and not topics.issubset(term for phrase, term in _TOPICS.items() if phrase in content):
            continue
        score = len(topics) + len(terms.intersection(BIGRAM.findall(_CIVIC_REQUEST.sub(" ", content))))
        if score:
            key = claim.document_id, claim.effective_date
            matches[claim.claim_id] = key, score
            best[key] = max(score, best.get(key, 0))
    return {cid for cid, (key, score) in matches.items() if score == best[key]}


def _prefer_rules(claims: list[Claim], plan: Plan) -> list[Claim]:
    """Omit individual orders where the same policy fully states the requested rule."""
    rules = {}
    for claim in claims:
        if not _ILLUSTRATION.search(claim.original_quote):
            key = claim.document_id, claim.effective_date, claim.object
            rules.setdefault(key, set()).update(_fields(claim, plan))
    return [
        c for c in claims if not _ILLUSTRATION.search(c.original_quote)
        or set(plan.required) - rules.get((c.document_id, c.effective_date, c.object), set())
    ]


def _active_on(period: re.Match, day: date) -> bool:
    def parse(text: str, year: int = 0) -> date:
        parts = [int(n) for n in re.findall(r"\d+", text)]
        if len(parts) == 2:
            parts.insert(0, year)
        return date(*parts)

    try:
        start = parse(period["start"]) if period["start"] else date.min
        end = period["end"] or period["until"]
        return start <= day <= (parse(end, start.year) if end else date.max)
    except ValueError:
        return False


def _policy_terms(claims: list[Claim], required: set[str], plan: Plan) -> tuple[list[Claim], set[str]]:
    calculation = "calculation" in plan.intents
    applicant = plan.query.applicable_object
    payment = "补贴" in required or not required.isdisjoint(PAYMENT_FIELDS)
    show_rule = calculation or asks_subsidy_rule(plan.query.question)
    active = []
    conditions = set()
    inactive = set()
    for claim in claims:
        if claim.support != "extractive":
            active.append(claim)
            continue
        text = re.sub(r"\s+", "", normalized(claim.original_quote)).rstrip("。.")
        if payment and not show_rule and _PAYMENT_TERM.search(text):
            continue
        if field := payment_field(text):
            claim = claim.model_copy(update={"attribute": field})
        if calculation and _BACKGROUND.match(text):
            continue
        if applicant and applicant != "不限" and any(
            name and _APPLICANTS[name] != applicant for name, _, _ in _FEE.findall(text)
        ):
            continue
        if calculation and "办理时限" in required and _ADJUSTMENT.search(text):
            conditions.add(claim.claim_id)
        elif periods := list(_PERIOD.finditer(text)):
            standalone = len(periods) == 1 and _PERIOD_SUBJECT.fullmatch(_PERIOD.sub("", text))
            if standalone and not payment and re.search("补贴|补助", text):
                continue
            if not all(_active_on(period, claim.effective_date) for period in periods):
                if standalone or (calculation and APPLICANT_TERM.search(text)):
                    inactive.add((claim.document_id, claim.effective_date))
                continue
            if standalone:
                conditions.add(claim.claim_id)
        if calculation and (APPLICANT_TERM.search(text) or ("补贴" in required and _PAYMENT_TERM.search(text))):
            conditions.add(claim.claim_id)
        if payment and not calculation and check_applicant(plan, text.removeprefix("注:")):
            conditions.add(claim.claim_id)
        active.append(claim)
    return [c for c in active if (c.document_id, c.effective_date) not in inactive], conditions


def _select(plan: Plan, sources: tuple[Origin, ...]) -> tuple[Claim, ...]:
    def continues(first: str, step: str) -> bool:
        return _priority(first) and bool(_FOLLOW.match(step))

    required = set(plan.required)
    rows = plan.entities.get("row", ())
    safety = _safety(plan)
    calculation = "calculation" in plan.intents
    if calculation:
        required.add("办理时限" if "deadline" in plan.intents else "补贴")
    candidates = [
        claim for source in sources for claim in facts(source, plan, continues=continues if safety else None)
    ]
    conditions = set()
    if plan.query.domain == "civic":
        candidates, conditions = _policy_terms(candidates, required, plan)
    specific_exception = (
        plan.query.domain == "civic" and required == {"例外"}
        and re.search(r"能否|可否|是否|能不能|可以吗|受理吗|申请吗", plan.query.question)
    )
    matches = _specific_matches(candidates, plan) if not required or specific_exception else set()
    selected = {}
    exceptions = {}
    remote = {c.chunk_id for c in candidates if _REMOTE_STOP.search(c.text)}
    by_chunk = {(s.day, s.chunk.chunk_id): s for s in sources}
    parent_notes = {(s.table, note) for s in sources for note in s.chunk.footnotes}
    originals = {(s.table, s.chunk.text) for s in sources if not s.chunk.cells and not s.chunk.headers}
    locations = {field: plan.entities["exception_" + field] for field in ("page_number", "slide_number")
                 if plan.entities.get("exception_" + field)}
    pinned_note = locations or ("例外" in required and (plan.query.page_number or plan.query.slide_number))
    for claim in candidates:
        if (plan.query.domain == "equipment" and not safety
                and not _HAZARD.search(plan.query.question)
                and (_HAZARD.search(claim.text) or prohibits_running_for_records(claim.text) or _REMOTE_STOP.search(claim.text))):
            continue
        fields = _fields(claim, plan)
        if specific_exception and claim.claim_id not in matches:
            continue
        key = (claim.document_id, claim.effective_date, claim.text, claim.locator.table_id,
               claim.object, claim.attribute, claim.value, claim.unit)
        source = by_chunk[claim.effective_date, claim.chunk_id]
        signature = source.table, claim.original_quote
        note = signature in parent_notes
        if note and source.chunk.cells and (signature in originals or pinned_note):
            continue
        if "例外" in fields and any(str(getattr(claim.locator, k)) not in v for k, v in locations.items()):
            continue
        if note or claim.claim_id in conditions or ("例外" in fields and plan.query.domain == "civic"):
            exceptions[key] = claim
        relevant = bool(fields & required)
        if not required:
            relevant = claim.claim_id in matches
        if calculation and claim.support == "table" and "办理时限" in fields:
            relevant = bool(rows and "deadline" in plan.intents)
        if rows and fields & _ROW_FIELDS and claim.object not in rows and not calculation:
            relevant = False
        if safety:
            relevant = _priority(claim.text) or prohibits_running_for_records(claim.text)
            if missing_records(plan.query.question):
                if _CONTACT.search(claim.text) and claim.chunk_id in remote and _NEXT.search(claim.text):
                    relevant = True
            elif RECORDS.search(claim.text) or (_CONTACT.search(claim.text) and _NEXT.search(claim.text)):
                relevant = True
        if relevant:
            selected.setdefault(key, claim)
    used = {}
    for claim in selected.values():
        tables = used.setdefault((claim.document_id, claim.effective_date), set())
        if claim.support == "table":
            tables.add(claim.locator.table_id)
    for key, exception in exceptions.items():
        tables = used.get(key[:2])
        if tables and exception.locator.table_id and exception.locator.table_id not in tables:
            selected.pop(key, None)
        elif tables is not None:
            selected[key] = exception
    claims = list(selected.values())
    if safety:
        claims.sort(key=lambda c: (
            not _priority(c.text), not bool(_PRIORITY.search(c.text)),
            c.locator.page_number or 0, c.locator.block_index or 0,
        ))
    elif plan.query.domain == "equipment" and required and required <= {"服务材料", "凭证"}:
        claims = filing_claims(claims, equipment_request(plan))
    elif required & {"保修", "标准期限", "起算点", "延保"} and not _ILLUSTRATION.search(plan.query.question):
        claims = _prefer_rules(claims, plan)
    return with_unit_headers(claims, sources)


def _hazard_subject(text: str, *, condition: bool = False) -> str:
    event = (_STATE if condition else _HAZARD).search(text)
    if event:
        prefix = re.split(r"[，,。！？；;：:]", text[:event.start()])[-1].strip()
        actor = _EVENT_MODIFIERS.sub("", prefix).strip()
        if actor or not condition:
            return actor
        text = text[event.end():]
    if not condition:
        return ""
    device = _DEVICE.match(_CONDITION.sub("", text).strip())
    return device[1] if device else ""


def _procedure_complete(plan: Plan, claims: tuple[Claim, ...]) -> bool:
    if not claims or not _priority(claims[0].text):
        return False
    if any(c.chunk_id == claims[0].chunk_id and _FOLLOW.match(c.original_quote) for c in claims[1:]):
        return False
    first = PROHIBITION.split(claims[0].original_quote, 1)[0]
    requested = _hazard_subject(plan.query.question)
    actual = _hazard_subject(first)
    subject = actual or first
    if not plan.models and requested not in actual and actual not in requested:
        return False
    for claim in claims:
        quote = claim.original_quote
        if not same_device(first, quote):
            return False
        for warning in PROHIBITION.finditer(quote):
            clauses = [part.strip() for part in re.split(r"[，,。！？；;：:]", quote[:warning.start()])]
            subjects = [_hazard_subject(part, condition=bool(_CONDITION.search(part))) for part in clauses]
            if not _CONDITION.search(clauses[-1]):
                subjects.append(clauses[-1])
            subjects.extend(target[1] for target in _RUN_OBJECT.finditer(quote, warning.end()))
            if any(name not in subject and not re.fullmatch(r"[该本]?(?:设备|机器|装置)", name) for name in subjects):
                return False
    text = "\n".join(c.text for c in claims)
    if _NEGATED_STOP.search(text):
        return False
    action = _ACTION.search(text) or _REMOTE_STOP.search(text)
    rest = text[action.end():]
    if not _FOLLOW.search(rest):
        return False
    question = plan.query.question
    if RECORDS.search(question):
        if not RECORDS.search(text):
            return False
        if missing_records(question):
            return bool(_REMOTE_STOP.search(text) and _CONTACT.search(text)
                        and any(prohibits_running_for_records(c.text) for c in claims))
    return True


def _readings(claim: Claim, plan: Plan) -> Iterator[tuple[str, str, tuple]]:
    field = _TERMS[plan.query.domain].get(claim.attribute, claim.attribute)
    if plan.query.domain == "civic" and (claim.support == "extractive" or (field == "费用" and claim.unit)):
        text = re.sub(r"\s+", "", normalized(claim.original_quote))
        if field in PAYMENT_FIELDS:
            yield field, "", (payment_body(text.rstrip("。.")),)
            return
        fees = _FEE.findall(text) if claim.support == "extractive" else []
        if not fees and field == "费用" and claim.unit in {"元", "万元", "块钱", "人民币元"}:
            fees.append(("", claim.value, claim.unit))
        for subject, value, unit in fees:
            amounts, _ = measurement_key(value, unit)
            scale = 10000 if unit == "万元" else 1
            yield "费用", _APPLICANTS.get(subject, ""), (tuple(v * scale for v in amounts), "元")
        if field == "办理时限" and not _ADJUSTMENT.search(text):
            durations = [(claim.value, claim.unit)] if claim.unit else _DURATION.findall(text)
            for value, unit in durations:
                yield field, "", measurement_key(value, unit)
    elif (plan.query.domain == "equipment" and field in EQUIPMENT_UNITS) or (
        claim.support == "table" and field == "办理时限" and claim.unit
    ):
        yield field, "", measurement_key(claim.value, claim.unit)
    elif claim.support == "table" or (
        claim.support == "extractive" and claim.unit and field in {"标准期限", "保修"}
    ):
        yield field, "", (claim.value, claim.unit)


def _coverage(plan: Plan, claims: tuple[Claim, ...], sources: tuple[Origin, ...], today: date) -> str | None:
    """Check requested dimensions independently. A hit for one version cannot cover another."""
    if not claims or (_safety(plan) and not _procedure_complete(plan, claims)):
        return "UNCOVERED"
    days = plan.query.compare_dates or (plan.query.as_of or today,)
    fields = [(c, _fields(c, plan)) for c in claims if c.support != "calculation" and c.attribute != "表头单位"]
    equipment = plan.query.domain == "equipment"
    objects = equipment_subjects(equipment_request(plan)) if equipment else set()
    if objects:
        for day in days:
            mentioned = set().union(*(equipment_subjects(c.original_quote)
                                      for c, _ in fields if c.effective_date == day))
            if objects - mentioned:
                return "UNCOVERED"
    docs = {s.chunk.document.document_id: s.chunk.document for s in sources}
    comparisons = [key for key in ("region", "applicable_object", "service_item")
                   if len(plan.entities.get(key, ())) > 1]
    scopes = {}
    for claim, fs in fields:
        scope = (claim.effective_date, *(getattr(docs[claim.document_id], key) for key in comparisons))
        scopes.setdefault(scope, []).append((claim, fs))
    subjects = {c.claim_id: normalized(c.object).upper() for c, _ in fields}
    targets = plan.models or plan.entities.get("row") or ("",)
    for obj, subject, *scope in product(objects or ("",), targets, days, *(plan.entities[key] for key in comparisons)):
        group = [(c, fs) for c, fs in scopes.get(tuple(scope), ()) if (
            not obj or obj == c.object or equipment_subjects(c.original_quote) == {obj}
        ) and (
            not subject or subject == subjects[c.claim_id] or (not equipment and "例外" in fs)
            or (plan.entities.get("row") and not fs.intersection(_ROW_FIELDS))
            or ("calculation" in plan.intents and c.support == "extractive")
        )]
        if not group or set(plan.required).difference(*(fs for _, fs in group)):
            return "UNCOVERED"
        if subject and not any(subject == subjects[c.claim_id] for c, _ in group):
            return "UNCOVERED"
    bound = {(c.document_id, c.parent_id, c.locator.table_id, c.original_quote, c.effective_date) for c in claims}
    used = {c.chunk_id for c in claims if c.support == "table"}
    if any((s.chunk.document.document_id, s.chunk.parent_id, s.chunk.locator.table_id, note, s.day) not in bound
           for s in sources if s.chunk.chunk_id in used for note in s.chunk.footnotes):
        return "UNCOVERED"
    values = {}
    eligibility = {}
    for claim in claims:
        if "延保" in plan.required and (admitted := extension_allowed(claim.original_quote)) is not None:
            scope = claim.effective_date, claim.object
            if eligibility.setdefault(scope, admitted) != admitted:
                return "CONFLICT"
        for field, applicant, value in _readings(claim, plan):
            doc = docs[claim.document_id]
            key = (doc.region, doc.service_item, applicant or doc.applicable_object, claim.effective_date,
                   normalized(claim.object).upper(), field)
            if values.setdefault(key, value) != value:
                return "CONFLICT"
    return None


def _draft(plan: Plan, claims: tuple[Claim, ...], verify: bool, calendar: Calendar | None) -> Answer:
    if not claims:
        return _stop("UNCOVERED")
    calculations = ()
    if verify and "calculation" in plan.intents:
        result, trace = compute(plan, claims, calendar)
        claims += (result,)
        calculations = (trace,)
    return Answer(status="answered", reason_code="OK", answer=_render(claims), claims=claims,
                  citations=tuple(dict.fromkeys(c.citation_id for c in claims)), calculations=calculations)


def _provider(call: Callable, *args):
    try:
        return call(*args)
    except TimeoutError:
        raise
    except Exception as error:
        raise RuntimeError("provider failed") from error


def _provider_plan(plan: Plan) -> Plan:
    query = plan.query.model_copy(update={"history": ()})
    return plan.model_copy(update={"query": query, "variants": (query.question,)}, deep=True)


def _provider_chunk(chunk: Chunk) -> Chunk:
    doc = chunk.document.model_copy(update={"roles": (), "departments": (), "owner": None})
    return chunk.model_copy(update={
        "document": doc, "parent_text": "", "search_text": "", "normalized_text": "",
        "original_text": chunk.original_text if chunk.original_text in chunk.text else chunk.text,
    }, deep=True)


def _injected(generator, plan: Plan, sources: tuple[Origin, ...]) -> Answer:
    """Give an explicit provider only sanitized evidence, never retrieval sidecars or history."""
    safe = _provider_plan(plan)
    if callable(generator):
        context = tuple(Evidence(citation_id=s.citation_id, chunk=_provider_chunk(s.chunk), text=s.chunk.text)
                        for s in sources)
        output = _provider(generator, safe, context)
    elif callable(getattr(generator, "generate", None)):
        from ..answering import COMMON_SYSTEM

        prompt = (
            COMMON_SYSTEM + "\n仅选用本次提供的 claims，每行只写一条 text 和对应的 [citation_id]。"
            "保留原文的条件、例外和处理顺序。返回引用的 claims 原对象和 reason_code，回答成功时为 OK。"
            "不得自行执行计算。"
        )
        data = {"question": safe.query.question, "claims": [c.model_dump(mode="json") for c in _select(safe, sources)]}
        output = _provider(generator.generate, [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ])
        if isinstance(output, dict):
            output = {key: value for key, value in output.items() if key != "missing"}
    else:
        return _stop("GENERATION_FAILED")
    try:
        return Answer.model_validate(output.model_dump() if isinstance(output, Answer) else output)
    except ValueError:
        return _stop("GENERATION_FAILED")


def generate(
    plan: Plan, context: tuple[Evidence, ...], allowed: tuple[Document, ...], options: Options, *,
    today: date, disposition: str | None = None, calendar: Calendar | None = None, generator=None,
    verifier: SemanticVerifier | None = None, timings_ms: dict[str, float] | None = None,
) -> Answer:
    provider_usage: dict[str, int] = {}

    def finish(result: Answer) -> Answer:
        if generator is not None:
            return result.model_copy(update={"usage": provider_usage})
        usage = {"model": "extractive-v1", "cost": 0, "input_chars": sum(len(e.text) for e in context),
                 "output_chars": len(result.answer)}
        return result.model_copy(update={"usage": usage})

    if plan.clarify:
        return finish(_stop(plan.clarify))
    if plan.entities.get("unmatched_source"):
        return finish(_stop("UNCOVERED"))
    verify = options.verify or generator is not None or verifier is not None
    if disposition and verify:
        return finish(_stop(disposition))
    sources = origins(plan, context, allowed, today,
                      check_dates=verify or options.version_filter)
    if not sources:
        return finish(_stop("UNCOVERED"))
    start = monotonic()
    try:
        if generator is None or isinstance(generator, StreamAdapter):
            claims = _select(plan, sources)
            if generator is not None and claims:
                claims = _provider(generator.select, plan.query.question, claims, timings_ms, provider_usage)
            draft = _draft(plan, claims, verify, calendar)
        else:
            draft = _injected(generator, plan, sources)
    except CalculationError as exc:
        return finish(_stop(str(exc)))
    except TimeoutError:
        return finish(_stop("GENERATION_TIMEOUT"))
    except RuntimeError:
        return finish(_stop("GENERATION_FAILED"))
    finally:
        if timings_ms is not None:
            timings_ms["generate"] = (monotonic() - start) * 1000
    if verify:
        start = monotonic()
        draft = verify_answer(draft, plan, context, allowed, today=today, calendar=calendar, verifier=verifier)
        if timings_ms is not None:
            timings_ms["verify"] = (monotonic() - start) * 1000
    return finish(draft)


def verify_answer(
    answer: Answer, plan: Plan, context: tuple[Evidence, ...], allowed: tuple[Document, ...], *,
    today: date, calendar: Calendar | None = None, verifier: SemanticVerifier | None = None,
) -> Answer:
    """Rebind every fact. An optional independent semantic verifier can veto, never grant support."""
    if plan.clarify:
        return _stop(plan.clarify)
    if plan.entities.get("unmatched_source"):
        return _stop("UNCOVERED")
    if answer.status != "answered":
        stopped = _stop(answer.reason_code)
        return stopped if stopped.status == answer.status else _stop("GENERATION_FAILED")
    claims = answer.claims
    if (answer.reason_code != "OK" or not claims or answer.answer != _render(claims)
            or set(answer.citations) != {c.citation_id for c in claims}
            or len(answer.citations) != len(set(answer.citations))
            or len({c.claim_id for c in claims}) != len(claims)):
        return _stop("UNSUPPORTED")
    sources = origins(plan, context, allowed, today)
    lookup = {(s.citation_id, s.chunk.chunk_id, s.day): s for s in sources}
    try:
        expected = {c.claim_id: c for c in _select(plan, sources)}
    except CalculationError as exc:
        return _stop(str(exc))
    for c in claims:
        source = lookup.get((c.citation_id, c.chunk_id, c.effective_date))
        if not source or source.chunk.document.document_id != c.document_id:
            return _stop("UNSUPPORTED")
        if c.support != "calculation" and not supported(c, source, expected.get(c.claim_id)):
            return _stop("UNSUPPORTED")
    extracted = tuple(c for c in claims if c.support != "calculation")
    if len(extracted) != len(expected):
        return _stop("UNSUPPORTED")
    if plan.sources:
        families = {d.document_family_id for d in allowed if d.document_id in plan.sources}
        cited = {c.document_id for c in extracted}
        if families - {d.document_family_id for d in allowed if d.document_id in cited}:
            return _stop("UNCOVERED")
    if reason := _coverage(plan, claims, sources, today):
        return _stop(reason)
    try:
        if "calculation" in plan.intents:
            result, trace = compute(plan, extracted, calendar)
            if claims != (*extracted, result) or answer.calculations != (trace,):
                return _stop("UNSUPPORTED")
            if trace["op"] == "deadline":
                doc = lookup[result.citation_id, result.chunk_id, result.effective_date].chunk.document
                if not valid_on(doc, date.fromisoformat(trace["inputs"]["accepted_on"])):
                    return _stop("UNCOVERED")
                if any((c.value, c.unit) != (str(trace["inputs"]["workdays"]), "工作日")
                       for c in extracted if c.support == "table" and c.attribute == "办理时限"):
                    return _stop("CONFLICT")
        elif extracted != claims or answer.calculations:
            return _stop("UNSUPPORTED")
        if verifier is not None:
            safe = _provider_plan(plan)
            for claim in claims:
                source = lookup[claim.citation_id, claim.chunk_id, claim.effective_date]
                supported_claim = _provider(verifier, claim.model_copy(deep=True), _provider_chunk(source.chunk), safe)
                if type(supported_claim) is not bool:
                    return _stop("VERIFICATION_FAILED")
                if not supported_claim:
                    return _stop("UNSUPPORTED")
    except CalculationError as exc:
        return _stop(str(exc))
    except (TimeoutError, RuntimeError):
        return _stop("VERIFICATION_FAILED")
    return answer.model_copy(update={"verified": True, "usage": {}})
