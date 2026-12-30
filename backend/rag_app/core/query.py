"""Understand a question against an authorized catalog before retrieval."""

import re
import unicodedata
from calendar import monthrange
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, timedelta

from ..indexing import explicit_source
from .dictionaries import (
    ATTRIBUTES,
    CIVIC_COMPLETION,
    CIVIC_REWRITES,
    CIVIC_TOPICS,
    EQUIPMENT_ACTIONS,
    EQUIPMENT_WARNINGS,
    OBJECTS,
    PAYMENT_FIELDS,
    ROWS,
    UNITS,
    aliases,
)
from .models import Document, Domain, Options, Plan, Query


def _pattern(terms: Iterable[str]) -> str:
    return "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))


_UNIT = aliases(UNITS)
_UNIT_CASES = Counter(unit.casefold() for unit in UNITS)
_GROUPED_MONEY = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?=\s*万?元)")
_MEASURE = re.compile(r"(?<![A-Za-z0-9.])([+\-]?\d+(?:\.\d+)?)\s*(" + _pattern(_UNIT) + r")(?![a-zA-Z])")
_UNIT_SYMBOL = r"(?<![a-zA-Z0-9.])[+\-]?\d+(?:\.\d+)?\s*[a-zA-ZμΩ°]+(?:[/·][a-zA-ZμΩ°]+)*(?![a-zA-Z0-9])"
_LATIN = re.compile(rf"({_UNIT_SYMBOL})|[a-zA-Z]+")
_MODEL = re.compile(r"(?<![a-z0-9])(?:[a-z]+-?\d+[a-z0-9]*)(?:[-.][a-z0-9]+)*(?![a-z0-9])", re.IGNORECASE)
_CODE = re.compile(r"(?<![a-z0-9])D\d{2}(?![a-z0-9])", re.IGNORECASE)
_NUMBER = re.compile(r"[\[【(〔]\s*((?:19|20)\d\d)\s*[]】)〕]\s*(\d+)\s*号")
_LOOKUP = r"(?:查[询阅]?|看)(?:一?下)?"
_NUMBER_LEAD = re.compile(
    rf"(?:请|麻烦)?(?:帮我)?(?:{_LOOKUP}|依据|根据|依照|按照|参照|参考|文号|文件|政策|关于|"
    r"比较|对比|对照|解读|按|据|问|见|从|在|与|和|或|及|跟|为|是)$"
)
_TOPICS = aliases(CIVIC_TOPICS)
_WORDS = {domain: aliases(terms) | _UNIT for domain, terms in ATTRIBUTES.items()}
_WORDS["civic"].update(aliases(OBJECTS) | aliases(ROWS) | _TOPICS)
_WORDS["equipment"].update({t: t for t in (*EQUIPMENT_ACTIONS, *EQUIPMENT_WARNINGS)})
_LEXEME = {
    domain: re.compile(
        (_pattern(k for k in words if " " in k) or "(?!)")
        + r"|[a-zA-Z]+[a-zA-Z0-9]*(?:[-.][a-zA-Z0-9]+)*|\d+(?:\.\d+)?|"
        + _pattern(words) + r"|[\u3400-\u9fff]"
    )
    for domain, words in _WORDS.items()
}


def _normalize(text: str) -> str:
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    text = text.translate(str.maketrans("。−–‐“”", '.---""'))
    text = _GROUPED_MONEY.sub(lambda m: m[0].replace(",", ""), text)
    text = _NUMBER.sub(r"〔\1〕\2号", text)
    text = re.sub(r"\s*(〔\d{4}〕)", r"\1", text)
    text = _LATIN.sub(lambda m: m[0] if m[1] or m[0] in _UNIT else m[0].lower(), text)
    text = _MEASURE.sub(lambda m: m[1] + _UNIT[m[2]], text)
    return _MODEL.sub(lambda m: m[0].upper(), text)


def tokenize(text: str, domain: Domain) -> tuple[str, ...]:
    """Keep model codes intact and add bigrams for out-of-vocabulary Chinese names."""
    text = _normalize(text)
    words = _WORDS[domain]
    tokens = []
    previous = ""
    end = 0
    for match in _LEXEME[domain].finditer(text):
        term = match[0]
        word = words.get(term, term)
        tokens.append(word if _UNIT_CASES[word.casefold()] > 1 else word.casefold())
        if previous and end == match.start() and term[0] >= "\u3400":
            tokens.append(previous + term[0])
        previous = term[-1] if term[-1] >= "\u3400" else ""
        end = match.end()
    if domain == "civic" and "办理时限" not in tokens and CIVIC_COMPLETION.search(text):
        tokens.append("办理时限")
    return tuple(tokens)


_Entities = dict[str, tuple[str, ...]]
_Sources = dict[str, list[Document]]
_Scopes = dict[str, dict[str, str]]
_YEAR_OFFSETS = {"前": -2, "去": -1, "上": -1, "今": 0, "本": 0, "明": 1, "后": 2}
_DAY_OFFSETS = {"前天": -2, "昨天": -1, "昨日": -1, "明天": 1, "明日": 1, "后天": 2}
_RELATIVE_YEAR = rf"[{''.join(_YEAR_OFFSETS)}](?=年)"
_DATE = re.compile(
    rf"(?:((?<![a-zA-Z0-9])(?:19|20)\d\d|{_RELATIVE_YEAR})(?:年(?:\s*(\d+)月"
    rf"(?:\s*(\d+)(?:[日号]|(?!\d|{_pattern(_UNIT)})))?)?"
    r"|[-./](\d+)[-./](\d+)|-(\d+)|(?=$|\s|[?、,]|版|和|与|对比|政策|保修|标准))"
    rf"|({_pattern(_DAY_OFFSETS)}))"
)
_PUBLICATION = r"(?:发布|公布|印发|发文|制定)"
_LOCATION = re.compile(r"第\s*(\d{1,4})\s*(页|张(?:幻灯片)?|张?幻灯片)|(?:幻灯片|slide)\s*#?(\d{1,4})", re.IGNORECASE)
_EXCEPTION_LOCATION = re.compile(
    rf"(?:和|与|及|以及|、|还有)\s*(?:{_LOCATION.pattern})\s*(?:的|中|里)?\s*"
    r"(?:例外|脚注|注释|不予受理|不受理情形)", re.IGNORECASE,
)
_FILE = re.compile(r"(?<![\w.-])[\w.-]+\.(?:xlsx?|pdf|pptx?|docx?|csv|html?)(?![a-z0-9])", re.IGNORECASE)
_TITLE = re.compile(r"《([^》]+)》")
_DOC_SUFFIX = re.compile(r"(?:指南|细则|通告|公告|手册|文件|办法|规定|须知|政策|条例|通知|说明)$")
_SERVICE_ACTION = re.compile(r"(.{3,})(报名|预约|申办|办理|登记|备案|认领|申领|借用|增设)$")
_PERSON_NAME = re.compile(
    r"(工作人员|经办人|承办人|负责人|审批人员?|联系人|申请人)的?(?:姓名|名字|叫什么|是谁|姓什么)"
)
_MATERIAL_DUE = re.compile(r"最[晚迟](?:何时|什么时候|哪天|几号)?(?:提交|交|递交)(?:申请)?材料")
_PAYMENT_RULE = re.compile(r"(?:如何|怎么|怎样)(?:计|核)?算|计算(?:公式|规则|方式|方法)")
_PAYOUT = re.compile(
    r"(?:(?<!最高)(?<!最多)(?:能|可(?:以)?|会|应|实际|我)(?:申?领(?:取)?|拿|收|得|发(?:放)?|给|获(?:得)?|补[贴助]?|享受|到[手账])到?"
    r"(?:补[贴助])?|(?:我|本人)的补[贴助])(?:金额)?(?:是|为)?多少(?!个|次|人|月|天|比例)|"
    r"(?:具体|实发|实际|到手|到账)(?:金额|补[贴助])|(?:算一?下|算一份|测算|核算)(?:我的|个人)?(?:补[贴助]|金额)"
)
_DEADLINE = re.compile(
    r"办理截止日|办结日(?:期)?|办结截止日|(?<!提交)截止日期|到期日|"
    r"(?:哪一?[天日]|几号|何时|什么时候|最晚|最迟)(?:能|可以)?(?:办结|办完|办好|到期)|"
    r"(?:办理|办结)(?:时限|期限).{0,10}(?:截止日|最后一天|具体日期|对应的?日期|(?:截止|算)到哪一?[天日])"
)
_COMPARE = re.compile(r"对比|比较|区别|差异|不同|对照|相比|新旧|compare|\bvs\b")
_PAST = re.compile(
    r"新旧|当时|(?:历史|原来?|旧|以前|之前|过去|以往|往年)的?"
    r"(?:版本?|政策|文件|规定|规则|条款|标准|办法|细则|时期|年度)"
)
_CURRENT = re.compile(r"现行|最新|当前|现在|目前|今天|今日|新版|新政策")
_TIME_LABEL = rf"(?:{_PAST.pattern}|{_CURRENT.pattern})"
_TIME_REFERENCE = (
    rf"(?:{_DATE.pattern}|{_TIME_LABEL})(?:\s*的?\s*{_TIME_LABEL})?"
    r"(?:的?(?:政策|文件|规定|规则|版本|标准))?"
)
_TIME_LIST = rf"{_TIME_REFERENCE}(?:\s*[和与及、或]\s*{_TIME_REFERENCE})*"
_TIME_ACTION = (
    rf"(?:{_LOOKUP}|参考|考虑|按照?|根据|依据|依照|参照|遵循|[使适选采引沿套]?用|"
    r"执行|包含|包括|问|对比|比较|对照)"
)
_ONLY_TIME = re.compile(rf"[只仅]限?\s*{_TIME_ACTION}?\s*{_TIME_LIST}")
_EXCLUDED_TIME = re.compile(
    r"(?<![不没])(?:不(?:是|要|用|必|需(?:要)?|想|再)?|无[需须]|别|非|排除|忽略)\s*"
    rf"{_TIME_ACTION}?\s*{_TIME_LIST}|{_TIME_LIST}\s*都?(?:不[要用必]|无[需须])"
    rf"{_TIME_ACTION}(?=$|[\s,.;?!])"
)
_CODE_JOIN = r"[a-zA-Z0-9][._-]?[a-zA-Z0-9]"
_SCOPE = ("region", "service_item", "applicable_object")


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _single(items: tuple[str, ...]) -> str:
    return items[0] if len(items) == 1 else ""


def _terms(text: str, words: dict[str, str]) -> tuple[str, ...]:
    if not words:
        return ()
    return _unique(words[m[0]] for m in re.finditer(_pattern(words), text))


def _catalog(documents: tuple[Document, ...]) -> tuple[_Sources, _Scopes]:
    sources: _Sources = {}
    nicknames: _Sources = {}
    scopes = {"region": {}, "service_item": {}, "applicable_object": aliases(OBJECTS)}
    for doc in documents:
        if doc.domain == "civic" and not doc.region:
            scopes["region"]["市级"] = "市级"
        for field in _SCOPE:
            value = getattr(doc, field)
            if value and value != "不限":
                scopes[field][value] = value
        if len(doc.region) > 2 and doc.region.endswith(("区", "市", "县")):
            scopes["region"][doc.region[:-1]] = doc.region
        names = [doc.title, doc.filename, doc.document_number, doc.document_id]
        for alias in doc.aliases:
            if len(alias.strip()) < 2:
                continue
            if doc.domain == "civic":
                nicknames.setdefault(_normalize(alias), []).append(doc)
                continue
            if _MODEL.fullmatch(alias) and not _CODE.fullmatch(alias):
                continue
            letters = iter(doc.service_item)
            if not all(ch in letters for ch in alias):
                names.append(alias)
        if code := _CODE.match(doc.filename):
            names.append(code[0])
        for name in names:
            if len(name.strip()) >= 2:
                sources.setdefault(_normalize(name).casefold(), []).append(doc)
    services = scopes["service_item"]
    for item in tuple(services):
        if match := _SERVICE_ACTION.fullmatch(item):
            services.setdefault(match[2] + match[1], item)
    for alias, docs in nicknames.items():
        if alias.casefold() in sources:
            continue
        item = _single(_unique(d.service_item for d in docs))
        letters = iter(item)
        shared = len({d.region for d in docs}) > 1
        if item and not _DOC_SUFFIX.search(alias) and (shared or all(ch in letters for ch in alias)):
            services.setdefault(alias, item)
        else:
            sources[alias.casefold()] = docs
    return sources, scopes


def _district_prefix(prefix: str, documents: list[Document]) -> bool:
    for doc in documents:
        if doc.domain == "civic" and doc.region and prefix.endswith(doc.region):
            lead = prefix.removesuffix(doc.region)
            if not lead or _NUMBER_LEAD.fullmatch(lead):
                return True
    return False


def _sources(text: str, catalog: _Sources, entities: _Entities) -> tuple[tuple[str, ...], str]:
    folded = text.casefold()
    known = sorted((key for key in catalog if key in folded), key=len, reverse=True)
    filenames = [key for key in known if _FILE.fullmatch(key)]
    pattern = "|".join(filter(None, (
        _TITLE.pattern, _FILE.pattern, _pattern(known), _CODE.pattern, _NUMBER.pattern,
    )))
    numbers, names, nicknames, ids, explicit_ids, unknown = [], [], [], [], [], []
    ambiguous = {}

    def capture(match: re.Match) -> str:
        raw = match[0]
        key = raw.strip("《》").casefold()
        prefix = ""
        if _FILE.fullmatch(raw):
            for filename in filenames:
                if key.endswith(filename) and not re.search(r"[a-z0-9._-]$", key[:-len(filename)]):
                    prefix, key = raw[:-len(filename)], filename
                    break
        elif raw[0] != "《" and key in catalog:
            before = text[max(0, match.start() - 2):match.start()]
            after = text[match.end():match.end() + 2]
            if (_NUMBER.search(raw) and (issuer := re.search(r"\w+$", text[:match.start()]))
                    and not _NUMBER_LEAD.search(issuer[0])
                    and not _district_prefix(issuer[0], catalog[key])):
                unknown.append(issuer[0] + raw)
                return " "
            if re.search(_CODE_JOIN + "$", before + raw[0]) or re.match(_CODE_JOIN, raw[-1] + after):
                return raw
        matches = catalog.get(key, [])
        if not matches:
            unknown.append(raw)
        if (len({d.document_family_id for d in matches if d.domain == "equipment"}) > 1
                or len({d.service_item for d in matches if d.domain == "civic"}) > 1):
            ambiguous[raw] = {d.document_id for d in matches}
            return prefix + " "
        for doc in matches:
            ids.append(doc.document_id)
            direct = key == _normalize(doc.document_id).casefold()
            if direct:
                explicit_ids.append(doc.document_id)
            if key == _normalize(doc.document_number).casefold() or _CODE.fullmatch(key):
                numbers.append(doc.document_number)
            elif not direct:
                name = doc.filename if _FILE.fullmatch(key) else doc.title
                if key != _normalize(name).casefold():
                    nicknames.extend(a for a in doc.aliases if _normalize(a).casefold() == key)
                else:
                    names.append(name)
        return prefix + " "

    text_without_sources = re.sub(pattern, capture, text, flags=re.IGNORECASE)
    entities["ambiguous_source"] = tuple(name for name, choices in ambiguous.items() if choices.isdisjoint(ids))
    entities.update(document_id=_unique(explicit_ids), document_name=_unique(names), document_number=_unique(numbers),
                    document_alias=_unique(nicknames), unmatched_source=_unique(unknown))
    return _unique(ids), text_without_sources


def _dates(text: str, entities: _Entities, today: date | None) -> tuple[tuple[date, ...], bool]:
    days, accepted, years, months, published = [], [], [], [], []
    entities["accepted_on"] = ()
    text = _MODEL.sub(" ", text)
    for m in _DATE.finditer(text):
        year, month, day, alt_month, alt_day, iso_month, relative_day = m.groups()
        month = month or alt_month or iso_month
        day = day or alt_day
        if len(month or "") > 2 or len(day or "") > 2:
            return (), True
        try:
            if relative_day:
                if not today:
                    return (), True
                value = today + timedelta(days=_DAY_OFFSETS[relative_day])
                month, day = str(value.month), str(value.day)
            else:
                if year in _YEAR_OFFSETS:
                    if not today:
                        return (), True
                    year = str(today.year + _YEAR_OFFSETS[year])
                value = date(int(year), int(month or 1), int(day or 1))
        except (ValueError, OverflowError):
            return (), True
        if (re.match(r"\s*[之以][前后]", text[m.end():])
                or re.search(r"(?<![不未])[早晚]于\s*$", text[:m.start()])):
            return (), True
        if (re.search(rf"{_PUBLICATION}(?:日期?|时间)?(?:为|是|于|在|:)?\s*$", text[:m.start()])
                or re.match(rf"\s*{_PUBLICATION}", text[m.end():])):
            published.append(m[0])
        elif (re.search(r"受理(?:日[期]?|时间)?(?:为|是|于|在|:)?\s*$", text[:m.start()])
                or re.match(r"\s*(?:正式|已|被)?受理(?!条件|范围|要求|材料|流程|对象|时限)", text[m.end():])):
            if not day:
                return (), True
            accepted.append(value)
        else:
            days.append(value)
            if not month:
                years.append(year)
            elif not day:
                months.append(value.isoformat()[:7])
    entities["accepted_on"] = _unique(d.isoformat() for d in accepted)
    entities["published"] = _unique(published)
    entities["time"] = _unique(d.isoformat() for d in days)
    entities["year"] = _unique(years)
    entities["month"] = _unique(months)
    return tuple(dict.fromkeys(days)), False


def equipment_request(plan: Plan) -> str:
    question = plan.query.question
    if plan.query.domain != "equipment" or not plan.sources:
        return question
    names = _pattern(
        _normalize(value) for key in ("document_name", "document_alias", "document_number", "document_id")
        for value in plan.entities.get(key, ()) if value
    )
    body = _TITLE.sub(" ", _normalize(question))
    return re.sub(names, " ", body, flags=re.IGNORECASE) if names else body


def _extract(text: str, domain: Domain, scopes: _Scopes) -> tuple[_Entities, str]:
    fields: _Entities = {}
    request = text
    if domain == "civic":
        services = scopes["service_item"]
        fields["service_item"] = _terms(text, services)
        if fields["service_item"]:
            request = re.sub(_pattern(services), " ", text)
        fields["region"] = _terms(request, scopes["region"])
        fields["applicable_object"] = _terms(request, scopes["applicable_object"])
        fields["row"] = _terms(request, aliases(ROWS))
    fields["model"] = _unique(code for code in _MODEL.findall(text) if not _CODE.fullmatch(code))
    measures = _MEASURE.findall(_LOCATION.sub(" ", _DATE.sub(" ", text)))
    fields["amount"] = _unique(n + unit for n, unit in measures if unit in {"元", "万元"})
    fields["quantity"] = tuple(n for n, _ in measures)
    fields["unit"] = tuple(unit for _, unit in measures)
    return fields, request


def _required(text: str, domain: Domain, services: tuple[str, ...] = ()) -> tuple[str, ...]:
    payment = ()
    if domain == "civic":
        text = _PERSON_NAME.sub(r"\1姓名", text)
        text = _MATERIAL_DUE.sub("提交期限", text)
        text = re.sub(_pattern(aliases(ROWS)), " ", text)
        text = re.sub(r"核定费用|实际费用|总费用|从(?:提交|交|递交)材料到", " ", text)
        text = re.sub(r"(?:等|受理后|办理|审批)(?:需要|要|需)?多久才(?:行|够)", "办理时限", text)
        text = re.sub(
            r"(?:持有?|具备|接入|达到|满足)(?:什么|哪种|何种)"
            r"|(?:要求(?:展示|带|有)?|应保留|需达到)(?:多少|几)(?=人|米|次|件|份|类|本|平方米|岁|小时|年|个月|天)"
            r"|(?:通知|送达)后(?:几|多少)[日天]内|多久才(?:行|够|能申请)",
            "受理条件", text,
        )
        if re.search(r"补[贴助]", text) or any(item.endswith(("补贴", "补助")) for item in services):
            payment = tuple(field for field, (ask, _) in PAYMENT_FIELDS.items() if ask.search(text))
            amount = (_PAYOUT.search(text) or _PAYMENT_RULE.search(text)
                      or re.search(r"比例|上限|封顶|(?<!核定)金额|多少钱|多少元", text))
            if payment or (_DEADLINE.search(text) and not amount):
                text = re.sub(r"补[贴助]", " ", text)
                for field in payment:
                    text = PAYMENT_FIELDS[field][0].sub(" ", text)
            if amount:
                text += "补贴"
        if _DEADLINE.search(text):
            text += "办理时限"
    else:
        text = re.sub(r"(材料|资料|凭证|发票|订单|单据)(?:的|状态|显示|有)?异常", r"\1", text)
    required = _terms(text, aliases(ATTRIBUTES[domain])) + payment
    if "故障" in required and "安全" not in required and re.search(r"先|顺序|应急|紧急|处置|如何处理|怎么处理", text):
        return (*required, "安全")
    return required


def _time_limits(text: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
    return tuple(ref[0] for clause in pattern.finditer(text) for ref in re.finditer(_TIME_REFERENCE, clause[0]))


def _time_conflict(query: Query, entities: _Entities, today: date | None) -> str | None:
    point = query.as_of or today
    selected = set(query.compare_dates or ((point,) if point else ()))
    for key in ("excluded_time", "only_time"):
        if not entities[key]:
            continue
        matched = set()
        for phrase in entities[key]:
            fields: _Entities = {}
            dates, invalid = _dates(phrase, fields, today)
            if invalid:
                return "MISSING_TIME"
            if dates:
                periods = (*fields["year"], *fields["month"])
                matched.update(d for d in selected if d in dates or d.isoformat().startswith(periods))
            elif today is None:
                if selected or (key == "excluded_time" and _CURRENT.search(phrase)):
                    return "MISSING_TIME"
            elif _CURRENT.search(phrase):
                matched.update(selected & {today})
            else:
                matched.update(d for d in selected if d < today)
        conflicts = matched if key == "excluded_time" else selected - matched
        if conflicts:
            return "AMBIGUOUS_SCOPE" if query.as_of or query.compare_dates else "MISSING_TIME"
    return None


def _time_and_location(
    query: Query, text: str, rest: str, entities: _Entities, source: Document | None,
    today: date | None, required: tuple[str, ...],
) -> tuple[Query, str | None]:
    days, invalid = _dates(rest, entities, today)
    changes = {}
    clarify = None
    explicit = query.compare_dates or ((query.as_of,) if query.as_of else ())
    past = _PAST.search(rest)
    current = _CURRENT.search(rest)
    compare_now = current and days and (_COMPARE.search(rest) or len(entities["only_time"]) > 1)
    if compare_now and today and not explicit and today not in days:
        days = (*days, today)
        entities["time"] = (*entities["time"], today.isoformat())
    comparison = query.compare_dates or "新旧" in rest or compare_now or (past and current)
    if current and today and days and not comparison and not explicit:
        explicit = (today,)
    if invalid or (comparison and len(set(explicit or days)) < 2):
        clarify = "MISSING_TIME"
    elif current and explicit and today not in explicit:
        clarify = "AMBIGUOUS_SCOPE" if today else "MISSING_TIME"
    elif query.domain == "civic" and entities["accepted_on"] and not days and not comparison:
        accepted = _single(entities["accepted_on"])
        if not accepted or (current and (not today or accepted != today.isoformat())):
            clarify = "MISSING_TIME"
        elif query.as_of and query.as_of.isoformat() != accepted:
            clarify = "AMBIGUOUS_SCOPE"
        else:
            changes["as_of"] = date.fromisoformat(accepted)
    elif past and not days and not explicit:
        if (source and source.status in {"DEPRECATED", "EXPIRED"}
                and source.effective_from and source.effective_to):
            changes["as_of"] = source.effective_from
            entities["time_from_document"] = (source.document_id,)
        else:
            clarify = "MISSING_TIME"
    elif explicit and days:
        periods = (*entities.pop("year", ()), *entities.pop("month", ()))
        covered = tuple(p for p in periods if any(d.isoformat().startswith(p) for d in explicit))
        if any(day not in explicit and not day.isoformat().startswith(covered) for day in days):
            clarify = "AMBIGUOUS_SCOPE"
    elif not explicit:
        if len(days) == 1:
            changes["as_of"] = days[0]
        elif len(days) > 1:
            if len(days) <= 32 and (_COMPARE.search(rest) or re.search(r"分别|和|与|、", rest)):
                changes["compare_dates"] = days
            else:
                clarify = "MISSING_TIME"

    locations = {"page_number": [], "slide_number": []}
    if "首页" in rest:
        locations["page_number"].append("1")
    if legacy := explicit_source(text):
        for key, number in legacy["locator"].items():
            locations["slide_number" if key == "slide" else key].append(str(number))
    mentions = tuple(_LOCATION.finditer(rest))
    for m in mentions:
        field = "page_number" if m[2] == "页" else "slide_number"
        locations[field].append(m[1] or m[3])
    local_exception = (
        query.domain == "civic" and not query.page_number and not query.slide_number
        and len(mentions) == 1 and "首页" not in rest
        and "例外" in required and len(required) > 1 and _EXCEPTION_LOCATION.search(rest)
    )
    for field, values in locations.items():
        entities[field] = _unique(values)
        if number := _single(entities[field]):
            if not int(number) or getattr(query, field) not in (None, int(number)):
                clarify = "AMBIGUOUS_SOURCE"
            elif local_exception:
                entities["exception_" + field] = (number,)
            else:
                changes[field] = int(number)
    if len(entities["page_number"]) + len(entities["slide_number"]) > 1:
        clarify = "AMBIGUOUS_SOURCE"
    effective = query.model_copy(update=changes)
    return effective, clarify or _time_conflict(effective, entities, today)


def _civic_scope(
    query: Query, docs: tuple[Document, ...], sources: tuple[str, ...], entities: _Entities,
    required: tuple[str, ...], today: date | None,
) -> tuple[Query, str | None]:
    ids = query.document_ids or sources
    selected = [d for d in docs if d.document_id in ids]
    scope = {}
    for field in _SCOPE:
        values = entities[field] or _unique(getattr(d, field) for d in selected)
        value = getattr(query, field)
        if value and entities[field] and entities[field] != (value,):
            return query, "AMBIGUOUS_SCOPE"
        if single := value or _single(values):
            scope[field] = single
            entities[field] = (single,)
    query = query.model_copy(update=scope)
    if entities["unmatched_source"] or entities["ambiguous_source"]:
        return query, None
    if not entities["service_item"] and not ids:
        return query, "MISSING_SERVICE" if required or entities["row"] else None

    candidates = [
        d for d in (selected if ids else docs)
        if (not entities["service_item"] or d.service_item in entities["service_item"])
        and (not entities["applicable_object"] or d.applicable_object in ("", "不限", *entities["applicable_object"]))
        and (not entities["region"] or d.region in ("", "市级", *entities["region"]))
    ]
    point = query.as_of or today
    days = query.compare_dates or ((point,) if point else ())
    for period in (*entities.get("year", ()), *entities.get("month", ())):
        if len(period) == 4:
            start, end = date(int(period), 1, 1), date(int(period), 12, 31)
        else:
            start = date.fromisoformat(period + "-01")
            end = start.replace(day=monthrange(start.year, start.month)[1])
        if any(d.status != "PENDING_REVIEW" and (
            (d.effective_from and start < d.effective_from <= end)
            or (d.effective_to and start <= d.effective_to < end)
        ) for d in candidates):
            return query, "MISSING_TIME"
    if days:
        candidates = [d for d in candidates if d.status != "PENDING_REVIEW" and d.effective_from
                      and any(d.effective_from <= day <= (d.effective_to or date.max) for day in days)]
    else:
        candidates = [d for d in candidates if d.status == "ACTIVE"]
    if not candidates:
        return query, None
    city = [d for d in candidates if d.region in ("", "市级")]
    if not entities["region"]:
        if not city:
            return query, "MISSING_REGION"
        query = query.model_copy(update={"region": "市级"})
        candidates = city
    if not entities["applicable_object"] and not any(d.applicable_object in ("", "不限") for d in candidates):
        return query, "MISSING_OBJECT"
    return query, None


def asks_subsidy_rule(text: str) -> bool:
    return bool(_PAYMENT_RULE.search(text) or re.search(
        r"补[贴助](?:的)?(?:标准|规则|金额|基数)|比例|上限|封顶|最高|最多|舍入|小数", text,
    ))


def _intent(
    text: str, query: Query, entities: _Entities, required: tuple[str, ...], sources: tuple[str, ...],
) -> tuple[list[str], str | None]:
    intents = []
    missing = None
    if (sources or entities["unmatched_source"] or entities["ambiguous_source"] or query.document_ids
            or query.page_number or query.slide_number or entities["page_number"] or entities["slide_number"]):
        intents.append("source")
    if entities["ambiguous_source"]:
        missing = "AMBIGUOUS_SOURCE"
    if (query.as_of or query.compare_dates or entities.get("excluded_time")
            or _PAST.search(text) or _CURRENT.search(text) or "有效" in text):
        intents.append("temporal")
    if (query.compare_dates or any(len(entities.get(k, ())) > 1 for k in (*_SCOPE, "model"))
            or _COMPARE.search(text)):
        intents.append("compare")
    risk = "安全" in required or ("故障" in required and re.search(r"异常|危险|安全|紧急|优先", text))
    conditional = re.search(r"适用|能否|是否可以|能不能|可以.*吗", text)
    if query.domain == "civic":
        conditional = conditional or re.search(r"(?:是否|能|会被|可以)受理|允许.*吗|能.*[吗不][?.]?$", text)
    if risk or {"受理条件", "适用对象", "例外"} & set(required) or conditional:
        intents.append("condition")
    if entities.get("row") or re.search(r"表格|表中|表里|清单|单元格|第\d+行", text):
        intents.append("table")
    if risk or {"办理流程", "操作步骤"} & set(required):
        intents.append("process")

    calculate = re.search(r"帮.*算|请计算|算算|算出|计算一下|换算|求出|合计", text)
    if "补贴" in required and _PAYMENT_RULE.search(text):
        calculate = None
    deadline = query.domain == "civic" and _DEADLINE.search(text)
    subsidy = "补贴" in required and (
        calculate or entities["amount"] or _PAYOUT.search(text)
    )
    if calculate or deadline or subsidy:
        intents.append("calculation")
        uncertain = re.search(
            r"估[计算]|大约|大概|约\s*\d|左右|至少|至多|超过|不[满足]|大于|小于|[<>~≈≥≤]|"
            r"负\s*\d|\d\s*(?:到|至|或|,|-|—)\s*\d+(?:\.\d+)?万?元", text,
        )
        if subsidy:
            intents.append("subsidy")
            if uncertain or not re.fullmatch(r"\d+(?:\.\d+)?万?元", _single(entities["amount"])):
                missing = "MISSING_PARAMETER"
        if deadline:
            intents.append("deadline")
            if uncertain or len(entities["accepted_on"]) != 1:
                missing = "MISSING_PARAMETER"
    if (risk or len(required) > 1 or len(entities.get("row", ())) > 1 or "compare" in intents
            or re.search(r"综合|汇总|分别|结合", text)):
        intents.append("multi_evidence")
    general = {"保修", "延保", "标准期限", "起算点", "服务材料", "凭证", "安全", "故障", "例外"}
    if query.domain == "equipment" and not entities["model"] and "source" not in intents and set(required) - general:
        missing = "MISSING_MODEL"
    return intents or ["fact"], missing


def _history(query: Query, text: str, scopes: _Scopes, entities: _Entities) -> tuple[str, ...]:
    if not re.search(r"这[个款项台]|该[款项型机]|上述|它|那|呢", text):
        return ()
    for previous in reversed(query.history):
        prior, _ = _extract(_normalize(previous), query.domain, scopes)
        if any(len(prior.get(field, ())) > 1 and not entities.get(field) for field in (*_SCOPE, "model")):
            return ()
        if entities.get("service_item") and prior.get("service_item") != entities["service_item"]:
            continue
        additions = []
        for field in (*_SCOPE, "model"):
            if not entities.get(field) and not getattr(query, field, "") and _single(prior.get(field, ())):
                entities[field] = prior[field]
                additions.extend(prior[field])
        if additions:
            return tuple(additions)
    return ()


_PROTECTED_WORDS = {
    domain: aliases(terms) | aliases(OBJECTS) | {
        word: word for word in (*ATTRIBUTES["equipment"]["安全"], *EQUIPMENT_ACTIONS, *EQUIPMENT_WARNINGS)
    }
    for domain, terms in ATTRIBUTES.items()
}
_PROTECTED_WORDS["civic"].update(_TOPICS)
_PROTECTED = {
    domain: re.compile(
        rf"{_UNIT_SYMBOL}|[+\-]?\d+(?:\.\d+)?|[≥≤=<>%≠≈]|不?(?:[大小高低多少等]于|超过)|至少|至多|最多|最少|"
        r"上限|下限|以上|以下|[以之][内外]|除外|不(?:得|必|能|可|应|许|用|需要|允许|要求)|无需|无须|"
        rf"{_TIME_LABEL}|{_RELATIVE_YEAR}年|{_pattern(_DAY_OFFSETS)}|[之以][前后]|[早晚]于|"
        r"[不没无否非未勿禁拒免别只仅]|排除|忽略|(?:not|never|without)|"
        + _pattern(words), re.IGNORECASE,
    )
    for domain, words in _PROTECTED_WORDS.items()
}


def _protected(text: str, domain: Domain, today: date | None) -> tuple[tuple[str, ...], _Entities]:
    dates: _Entities = {}
    _dates(text, dates, today)
    words = _PROTECTED_WORDS[domain]
    return tuple(words.get(word, word) for word in _PROTECTED[domain].findall(text)), dates


def _variants(
    query: Query, text: str, scopes: _Scopes, catalog: _Sources, additions: tuple[str, ...],
    rewriter: Callable[[str], str] | None, today: date | None,
) -> tuple[tuple[str, ...], str]:
    original = (query.question,)
    contextual = " ".join((*additions, text))
    if rewriter is None:
        if query.domain == "civic":
            names = CIVIC_REWRITES | aliases(ROWS)
            for terms in scopes.values():
                names.update(terms)
        else:
            terms = ATTRIBUTES[query.domain]
            names = aliases({k: terms[k] for k in ("操作步骤", "起算点", "噪声")})
        proposed = re.sub(_pattern(names), lambda match: names[match[0]], contextual)
        if query.domain == "civic":
            proposed = re.sub(r"(补贴|补助)多少(?:钱)?(?=呢?\s*[?!.]?$)", r"\1金额是多少", proposed)
    else:
        try:
            proposed = rewriter(" ".join((*additions, query.question)))
        except Exception as error:
            if isinstance(error, MemoryError):
                raise
            return original, "rewrite_failed"
    if not isinstance(proposed, str) or not proposed.strip() or len(proposed) > 2000:
        return original, "rewrite_failed"
    normalized = _normalize(proposed)
    if normalized == text:
        return original, "unchanged"
    before, request = _extract(contextual, query.domain, scopes)
    after, revised = _extract(normalized, query.domain, scopes)
    if (_protected(contextual, query.domain, today) != _protected(normalized, query.domain, today)
            or before != after
            or _required(request, query.domain, before.get("service_item", ()))
            != _required(revised, query.domain, after.get("service_item", ()))
            or _LOCATION.search(normalized) or _sources(normalized, catalog, {})[1] != normalized):
        return original, "protected_change"
    return (*original, proposed), "history" if additions else "rewritten"


def understand(
    query: Query, documents: tuple[Document, ...], options: Options, *,
    rewriter: Callable[[str], str] | None = None, today: date | None = None,
) -> Plan:
    question = query.question
    if not options.understand:
        return Plan(query=query, normalized=question, variants=(question,), rewrite_reason="disabled")

    text = _normalize(question)
    documents = tuple(doc for doc in documents if doc.domain == query.domain)
    catalog, scopes = _catalog(documents)
    entities: _Entities = {}
    sources, rest = _sources(text, catalog, entities)
    entities["excluded_time"] = _time_limits(rest, _EXCLUDED_TIME)
    if entities["excluded_time"]:
        rest = _EXCLUDED_TIME.sub(" ", rest)
    entities["only_time"] = _time_limits(rest, _ONLY_TIME)
    fields, request = _extract(rest, query.domain, scopes)
    entities.update(fields)
    source_id = _single(query.document_ids or entities["document_id"] or sources)
    source = next((d for d in documents if d.document_id == source_id), None) if source_id else None
    additions = ()
    if options.rewrite and query.history and not sources:
        additions = _history(query, rest, scopes, entities)
    services = entities.get("service_item", ())
    if query.domain == "civic" and not services:
        ids = query.document_ids or sources
        item = query.service_item or _single(_unique(d.service_item for d in documents if d.document_id in ids))
        services = (item,) if item else ()
    required = _required(request, query.domain, services)
    effective, clarify = _time_and_location(query, text, rest, entities, source, today, required)
    if query.domain == "civic":
        effective, missing = _civic_scope(effective, documents, sources, entities, required, today)
        clarify = clarify or missing
    intents, missing = _intent(request, effective, entities, required, sources)
    clarify = clarify or missing
    if clarify:
        intents.append("clarify")

    variants = (question,)
    if "source" in intents:
        reason = "exact_source"
    elif not options.rewrite or clarify:
        reason = "disabled" if not options.rewrite else "clarify"
    else:
        variants, reason = _variants(query, text, scopes, catalog, additions, rewriter, today)
    return Plan(
        query=effective, normalized=text, variants=variants, intents=tuple(intents),
        entities={k: v for k, v in entities.items() if v}, sources=sources,
        required=required, models=entities["model"], clarify=clarify, rewrite_reason=reason,
    )
