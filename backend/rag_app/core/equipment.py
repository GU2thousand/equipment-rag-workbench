import re

from ..source_claims import normalized
from .dictionaries import BIGRAM
from .models import Claim, Plan

_EQUIPMENT_PROMPT = re.compile(
    r"请问|查询|请查|根据|按照|依据|分别|具体|有关|表格|表中|表里|第\d+[页行张]|说明书|手册|"
    r"是否|是什么|是多少|什么|多少|怎么|哪里|如何|可以|需要|应该|告诉我|规定|要求|申请|办理|"
    r"有哪些|哪些|列出|查阅|以及|[、和与及的]"
)


def filing_claims(claims: list[Claim], question: str) -> list[Claim]:
    request = re.sub(r"材料|资料|凭证|报修|售后|哪种|是否|提供|提交", " ", _EQUIPMENT_PROMPT.sub(" ", question))
    terms = set(BIGRAM.findall(request))
    if re.search(r"遗失|丢失|丢了|找不到", question) and not any(
        re.search(r"遗失|丢失|丢了|找不到|无原件|无法提供", c.original_quote) for c in claims
    ):
        return []
    matched = [c for c in claims if terms.intersection(BIGRAM.findall(c.original_quote))]
    if not matched:
        return claims
    keep = {c.claim_id for c in matched}
    contexts = {c.citation_id for c in matched}
    return [
        c for c in claims if c.claim_id in keep or (
            c.citation_id in contexts and (c.locator.table_id or re.search(r"不得|不能|不可|必须|仅限", c.original_quote))
        )
    ]


def _asked_columns(topics: set[str], columns: set[str]) -> set[str]:
    if topics and topics <= {"参数", "规格", "技术参数", "全部参数", "所有参数", "详细参数", "规格参数"}:
        return columns
    selected = set()
    for topic in topics:
        matches = {name for name in columns if topic.casefold() in name.casefold()}
        if topic in columns:
            selected.add(topic)
        elif len(matches) == 1:
            selected.update(matches)
        else:
            return set()
    return selected


def topic_claims(candidates: list[Claim], question: str, plan: Plan) -> set[str]:
    text = _EQUIPMENT_PROMPT.sub(" ", question)
    topics = set(re.findall(r"[\u3400-\u9fff]{2,}|[a-zA-Z]{2,}", text))
    cells = [c for c in candidates if c.support == "table"]
    if plan.models:
        columns = _asked_columns(topics, {c.attribute for c in cells})
        if columns:
            for model in plan.models:
                if not columns.issubset(c.attribute for c in cells if normalized(c.object).upper() == model):
                    return set()
            return {c.claim_id for c in cells if c.attribute in columns}
    else:
        rows = [c for c in cells if c.object and c.object in text]
        if rows:
            explicit = {c.attribute for c in rows if c.attribute in question}
            return {c.claim_id for c in rows if c.attribute in explicit}
    terms = set(BIGRAM.findall(text))
    matches = {}
    coverage = {}
    strongest = {}
    for claim in candidates:
        if claim.support == "table":
            if plan.models:
                continue
            content = claim.original_quote.rsplit("\n", 1)[-1]
        else:
            content = claim.original_quote
            if plan.models and len(topics) == 1 and next(iter(topics)) not in content:
                continue
        common = terms.intersection(BIGRAM.findall(content))
        if common:
            key = claim.citation_id, claim.effective_date
            coverage.setdefault(key, set()).update(common)
            matches[claim.claim_id] = key, len(common)
            strongest[key] = max(strongest.get(key, 0), len(common))
    scores = {key: strongest[key] * len(terms) for key, terms in coverage.items()}
    best = max(scores.values(), default=0)
    return {
        cid for cid, (key, amount) in matches.items()
        if scores[key] == best and amount >= min(2, strongest[key])
    }
