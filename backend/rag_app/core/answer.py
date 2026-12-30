"""Local extractive generation with source-level and answer-level checks."""

import json
import re
from collections.abc import Callable
from datetime import date
from itertools import product
from time import monotonic

from ..source_claims import normalized
from .calculations import CalculationError, Calendar, compute
from .claims import (
    Origin,
    attributes,
    equipment_subjects,
    extension_allowed,
    facts,
    origins,
    supported,
)
from .dictionaries import ATTRIBUTES, aliases
from .eligibility import valid_on
from .models import Answer, Chunk, Claim, Document, Evidence, Options, Plan

SemanticVerifier = Callable[[Claim, Chunk, Plan], bool]

_CLARIFICATIONS = {
    "MISSING_REGION": "请补充办理区县。",
    "MISSING_SERVICE": "请补充要办理的事项。",
    "MISSING_OBJECT": "请补充申请人所属的适用群体。",
    "MISSING_MODEL": "请补充要查询的设备型号。",
    "MISSING_TIME": "请补充要查询的政策日期。",
    "MISSING_PARAMETER": "请补充计算所需的核定费用或受理日期。",
    "AMBIGUOUS_SOURCE": "请确认要查询的文件和具体位置。",
    "AMBIGUOUS_SCOPE": "请确认办理地区、事项和适用对象。",
}
_REFUSALS = {
    "UNCOVERED": "知识库缺少足以回答此问题的依据。",
    "REPEALED": "该政策已废止，未找到适用的替代版本。",
    "CONFLICT": "适用依据存在冲突，暂时无法确定。",
    "CALENDAR_UNAVAILABLE": "缺少完整的工作日历，无法确定办结日期。",
    "UNSUPPORTED": "当前证据无法支持完整结论。",
}
_ERRORS = {
    "GENERATION_FAILED": "生成服务异常，请稍后重试。",
    "GENERATION_TIMEOUT": "生成超时，请稍后重试。",
    "VERIFICATION_FAILED": "核验服务异常，请稍后重试。",
}
_HAZARD = re.compile(r"异常|危险|故障|事故|安全|应急|冒烟|起火|漏电|焦味|烧焦|异味|过热|风险")
_PRIORITY = re.compile(r"优先|首先|立即|第一时间|先(?!生)|首要|立刻")
_ACTION = re.compile(r"安全|停止|停机|停用|断电|切断|关闭|隔离|撤离|疏散|远离|保护|关停|断开|报警")
_FILING = re.compile(r"取证|凭证|证据|留存|保留|拍照|录像|记录|登记|存档|归档|截图|资料|材料|补证|补录|日志")
_COLLECT = re.compile(r"为.{0,8}(?:材料|资料|记录|日志|凭证|证据)|取证|补证|补录|拍照|录像|截图|留存|补齐|采集|收集")
_PROHIBIT = re.compile(r"禁止|不得|严禁|不应|不可|不要|切勿|不能|勿")
_FOLLOW = re.compile(r"再|然后|随后|上报|报修|报告|通知|联系|提交|排查|检修|确认|复核|转交")
_REMOTE_STOP = re.compile(r"(?:停止|中止|终止|暂停|结束|退出|断开).{0,6}远程|远程.{0,6}(?:停止|中止|终止|暂停)")
_NEGATED_STOP = re.compile(r"(?:不得|不要|不可|禁止|无需|不应|不能|勿|不必)(?:立即)?(?:停止|停机|断开|暂停|中止|终止)")
_CONTACT = re.compile(r"联系|联络|通知|报修|上报|拨打|转交|转接|转至|交由")
_NEXT = re.compile(r"随后|再|然后|同时|接着|并|之后")
_RUN = re.compile(r"(?:运行|运转|开机|通电|启动|重启|复现|操作|试机|重试)(?!日志|记录|说明|手册|参数|状态|数据)")
_ROW_FIELDS = {"受理条件", "办理时限", "申请材料"}
_TERMS = {domain: aliases(terms) for domain, terms in ATTRIBUTES.items()}
_ILLUSTRATION = re.compile(
    r"例如|举例|案例|示例|工单(?:号|编号)?\s*[:：]?\s*[A-Za-z0-9]"
    r"|(?:19|20)\d{2}[-./年]\d{1,2}[-./月]\d{1,2}(?!\d|日?(?:前|后|至|起|施行|生效))"
)


def _stop(reason: str) -> Answer:
    if reason in _CLARIFICATIONS:
        return Answer(status="clarify", reason_code=reason, answer=_CLARIFICATIONS[reason])
    if reason in _REFUSALS:
        return Answer(status="refused", reason_code=reason, answer=_REFUSALS[reason])
    if reason not in _ERRORS:
        reason = "GENERATION_FAILED"
    return Answer(status="system_error", reason_code=reason, answer=_ERRORS[reason])


def _render(claims: tuple[Claim, ...]) -> str:
    return "\n".join(f"{c.text} [{c.citation_id}]" for c in claims)


def _safety(plan: Plan) -> bool:
    question = plan.query.question
    return (
        plan.query.domain == "equipment"
        and bool(_HAZARD.search(question))
        and bool(re.search(r"顺序|优先|先做|处理|处置|应急|怎么办|如何|步骤|继续|补|缺|不全|不齐", question))
    )


def _priority(text: str) -> bool:
    return not _NEGATED_STOP.search(text) and bool(
        (_PRIORITY.search(text) and _ACTION.search(text)) or _REMOTE_STOP.search(text)
    )


def _unsafe_filing(text: str) -> bool:
    warning = _PROHIBIT.search(text)
    return bool(warning and _COLLECT.search(text) and _RUN.search(text, warning.end()))


def _missing_records(question: str) -> bool:
    return bool(_FILING.search(question) and re.search(r"缺|补|继续|不全|不足|不齐|未齐|没有", question))


def _fields(claim: Claim, plan: Plan) -> set[str]:
    if claim.support == "table":
        return {_TERMS[plan.query.domain].get(claim.attribute, claim.attribute)}
    fields = attributes(claim.original_quote, plan.query.domain)
    if "办理流程" in fields:
        fields.difference_update(_ROW_FIELDS)
    if _safety(plan) and _priority(claim.original_quote):
        fields.update(("安全", "故障", "操作步骤"))
    if _unsafe_filing(claim.original_quote):
        fields.add("服务材料")
    fields.add(claim.attribute)
    return fields


def _specific_match(claim: Claim, plan: Plan) -> bool:
    question = plan.query.question
    for term in (plan.query.region, plan.query.applicable_object, plan.query.service_item, *plan.models):
        if term:
            question = question.replace(term, "")
    terms = set(re.findall(r"(?=([\u3400-\u9fff]{2}))", question))
    terms.difference_update({"如何", "哪些", "是否", "什么", "申请", "办理", "有关", "需要", "规定", "可以", "多少"})
    return any(term in claim.text for term in terms)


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


def _select(plan: Plan, sources: tuple[Origin, ...]) -> tuple[Claim, ...]:
    required = set(plan.required)
    rows = plan.entities.get("row", ())
    safety = _safety(plan)
    calculation = "calculation" in plan.intents
    if calculation:
        required.add("办理时限" if "deadline" in plan.intents else "补贴")
    candidates = [claim for source in sources for claim in facts(source, plan)]
    selected = {}
    exceptions = {}
    remote = {c.chunk_id for c in candidates if _REMOTE_STOP.search(c.text)}
    parent_notes = {(s.chunk.document.document_id, s.chunk.parent_id, note)
                    for s in sources for note in s.chunk.footnotes}
    for claim in candidates:
        if (plan.query.domain == "equipment" and not safety
                and not _HAZARD.search(plan.query.question)
                and (_HAZARD.search(claim.text) or _unsafe_filing(claim.text) or _REMOTE_STOP.search(claim.text))):
            continue
        fields = _fields(claim, plan)
        key = claim.document_id, claim.effective_date, claim.text
        note = (claim.document_id, claim.parent_id, claim.original_quote) in parent_notes
        if note or ("例外" in fields and plan.query.domain == "civic"):
            exceptions[key] = claim
        relevant = bool(fields & required)
        if not required:
            relevant = (
                (bool(plan.models or rows or "table" in plan.intents) and claim.support == "table")
                or _specific_match(claim, plan)
            )
        if calculation and claim.support == "table" and "办理时限" in fields:
            relevant = bool(rows and "deadline" in plan.intents)
        if rows and fields & _ROW_FIELDS and claim.object not in rows and not calculation:
            relevant = False
        if safety:
            relevant = _priority(claim.text) or _unsafe_filing(claim.text)
            if _missing_records(plan.query.question):
                if _CONTACT.search(claim.text) and claim.chunk_id in remote and _NEXT.search(claim.text):
                    relevant = True
            elif _FILING.search(claim.text) or (_CONTACT.search(claim.text) and _NEXT.search(claim.text)):
                relevant = True
        if relevant:
            selected.setdefault(key, claim)
    used = {(c.document_id, c.effective_date) for c in selected.values()}
    for key, exception in exceptions.items():
        if key[:2] in used:
            selected[key] = exception
    claims = list(selected.values())
    if safety:
        claims.sort(key=lambda c: (
            not _priority(c.text), not bool(_PRIORITY.search(c.text)),
            c.locator.page_number or 0, c.locator.block_index or 0,
        ))
    elif required & {"保修", "标准期限", "起算点", "延保"} and not _ILLUSTRATION.search(plan.query.question):
        claims = _prefer_rules(claims, plan)
    return tuple(claims)


def _procedure_complete(plan: Plan, claims: tuple[Claim, ...]) -> bool:
    if not claims or not _priority(claims[0].text):
        return False
    text = " ".join(c.text for c in claims)
    if _NEGATED_STOP.search(text):
        return False
    action = _ACTION.search(text) or _REMOTE_STOP.search(text)
    rest = text[action.end():]
    if not (_FOLLOW.search(rest) or _FILING.search(rest)):
        return False
    question = plan.query.question
    if _FILING.search(question):
        if not _FILING.search(text):
            return False
        if _missing_records(question):
            return bool(_REMOTE_STOP.search(text) and _CONTACT.search(text)
                        and any(_unsafe_filing(c.text) for c in claims))
    return True


def _coverage(plan: Plan, claims: tuple[Claim, ...], sources: tuple[Origin, ...], today: date) -> str | None:
    """Check requested dimensions independently. A hit for one version cannot cover another."""
    if not claims or (_safety(plan) and not _procedure_complete(plan, claims)):
        return "UNCOVERED"
    days = plan.query.compare_dates or (plan.query.as_of or today,)
    fields = [(c, _fields(c, plan)) for c in claims if c.support != "calculation"]
    if plan.query.domain == "equipment":
        targets = equipment_subjects(plan.query.question)
        for day in days:
            mentioned = set().union(*(equipment_subjects(c.original_quote)
                                      for c, _ in fields if c.effective_date == day))
            if targets - mentioned:
                return "UNCOVERED"
    subjects = {c.claim_id: normalized(c.object).upper().split("、") for c, _ in fields}
    for day, subject in product(days, plan.models or plan.entities.get("row") or ("",)):
        group = [(c, fs) for c, fs in fields if c.effective_date == day and (
            not subject or subject in subjects[c.claim_id] or "例外" in fs
            or (plan.entities.get("row") and not fs.intersection(_ROW_FIELDS))
            or ("calculation" in plan.intents and c.support == "extractive")
        )]
        if not group or set(plan.required).difference(*(fs for _, fs in group)):
            return "UNCOVERED"
        if subject and not any(subject in subjects[c.claim_id] for c, _ in group):
            return "UNCOVERED"
    docs = {s.chunk.document.document_id: s.chunk.document for s in sources}
    bound = {(c.document_id, c.parent_id, c.original_quote, c.effective_date) for c in claims}
    used = {c.chunk_id for c in claims if c.support == "table"}
    if any((s.chunk.document.document_id, s.chunk.parent_id, note, s.day) not in bound
           for s in sources if s.chunk.chunk_id in used for note in s.chunk.footnotes):
        return "UNCOVERED"
    for field in ("region", "applicable_object", "service_item"):
        wanted = plan.entities.get(field, ())
        if len(wanted) > 1 and set(wanted) - {getattr(docs[c.document_id], field) for c in claims}:
            return "UNCOVERED"
    values = {}
    eligibility = {}
    for claim in claims:
        if "延保" in plan.required and (admitted := extension_allowed(claim.original_quote)) is not None:
            scope = claim.effective_date, claim.object
            if eligibility.setdefault(scope, admitted) != admitted:
                return "CONFLICT"
        if claim.support == "table" or (
            claim.support == "extractive" and claim.unit and claim.attribute in {"办理时限", "标准期限", "保修"}
        ):
            doc = docs[claim.document_id]
            key = (doc.region, doc.service_item, doc.applicable_object, claim.effective_date,
                   claim.object, claim.attribute)
            value = claim.value, claim.unit
            if values.setdefault(key, value) != value:
                return "CONFLICT"
    return None


def _draft(plan: Plan, sources: tuple[Origin, ...], options: Options, calendar: Calendar | None) -> Answer:
    claims = _select(plan, sources)
    if not claims:
        return _stop("UNCOVERED")
    calculations = ()
    if options.verify and "calculation" in plan.intents:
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


def _injected(generator, plan: Plan, sources: tuple[Origin, ...]) -> Answer:
    """Give an explicit provider only sanitized evidence, never retrieval sidecars or history."""
    query = plan.query.model_copy(update={"history": ()})
    safe = plan.model_copy(update={"query": query, "variants": (query.question,)}, deep=True)
    context = []
    for source in sources:
        chunk = source.chunk.model_copy(update={
            "parent_text": "", "search_text": "", "normalized_text": "", "original_text": source.chunk.text,
        })
        context.append(Evidence(citation_id=source.citation_id, chunk=chunk, text=chunk.text))
    if callable(generator):
        output = _provider(generator, safe, tuple(context))
    elif callable(getattr(generator, "generate", None)):
        from ..answering import COMMON_SYSTEM

        prompt = (
            COMMON_SYSTEM + "\n仅选用本次提供的 claims，每行只写一条 text 和对应的 [citation_id]。"
            "保留原文的条件、例外和处理顺序。返回引用的 claims 原对象和 reason_code，回答成功时为 OK。"
            "不得自行执行计算。"
        )
        data = {"question": query.question, "claims": [c.model_dump(mode="json") for c in _select(safe, sources)]}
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
    timings_ms: dict[str, float] | None = None,
) -> Answer:
    def finish(result: Answer) -> Answer:
        if generator is not None:
            return result
        usage = {"model": "extractive-v1", "cost": 0, "input_chars": sum(len(e.text) for e in context),
                 "output_chars": len(result.answer)}
        return result.model_copy(update={"usage": usage})

    if plan.clarify:
        return finish(_stop(plan.clarify))
    if plan.entities.get("unmatched_source"):
        return finish(_stop("UNCOVERED"))
    if disposition and options.verify:
        return finish(_stop(disposition))
    sources = origins(plan, context, allowed, today,
                      check_dates=options.verify or options.version_filter or generator is not None)
    if not sources:
        return finish(_stop("UNCOVERED"))
    start = monotonic()
    try:
        draft = _draft(plan, sources, options, calendar) if generator is None else _injected(generator, plan, sources)
    except CalculationError as exc:
        return finish(_stop(str(exc)))
    except TimeoutError:
        return finish(_stop("GENERATION_TIMEOUT"))
    except RuntimeError:
        return finish(_stop("GENERATION_FAILED"))
    finally:
        if timings_ms is not None:
            timings_ms["generate"] = (monotonic() - start) * 1000
    if options.verify or generator is not None:
        start = monotonic()
        draft = verify_answer(draft, plan, context, allowed, today=today, calendar=calendar)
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
    expected = {c.claim_id: c for c in _select(plan, sources)}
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
            for claim in claims:
                source = lookup[claim.citation_id, claim.chunk_id, claim.effective_date]
                if _provider(verifier, claim, source.chunk, plan) is not True:
                    return _stop("UNSUPPORTED")
    except CalculationError as exc:
        return _stop(str(exc))
    except (TimeoutError, RuntimeError):
        return _stop("VERIFICATION_FAILED")
    return answer.model_copy(update={"verified": True, "usage": {}})
