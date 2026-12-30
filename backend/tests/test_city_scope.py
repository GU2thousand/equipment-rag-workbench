from datetime import date
from hashlib import sha256

import pytest
from rag_app.core import eligibility
from rag_app.core.catalog import Snapshot
from rag_app.core.models import Block, Document, Parsed, Principal, Query
from rag_app.core.pipeline import Workbench

TODAY = date(2026, 7, 1)
PAST = date(2025, 12, 31)
QUESTION = "花台修缮的申请材料有哪些？"


def policy(key, region, material, **changes):
    text = f"花台修缮申请材料为{material}。"
    fields = {
        "document_id": key, "document_family_id": key, "document_version": "1",
        "document_number": f"园服〔2024〕{key}号", "title": f"{region}花台修缮指南",
        "region": region, "service_item": "花台修缮", "effective_from": date(2024, 1, 1),
        "source_hash": sha256(f"{key}\n{text}".encode()).hexdigest(),
    }
    return Parsed(
        document=Document(**(fields | changes)),
        blocks=(Block(block_id=key, original_text=text),),
    )


CITY = policy("103", "市级", "施工图")
LOCAL = policy("105", "荷塘区", "预算表")


def test_city_fallback_requires_clarification_before_ranking_different_local_rules():
    result = Workbench((CITY, LOCAL), today=TODAY).ask(Query(question=QUESTION))
    assert (result.answer.status, result.answer.reason_code) == ("clarify", "MISSING_REGION")
    assert result.plan.clarify == "MISSING_REGION" and "clarify" in result.plan.intents
    assert not result.plan.query.region and not result.answer.claims
    assert not result.retrieval.context and not result.retrieval.candidates
    assert not result.retrieval.trace["dense"] and not result.retrieval.trace["bm25"]


@pytest.mark.parametrize(("request_query", "expected"), [
    (Query(question="市级" + QUESTION), "103"),
    (Query(question=QUESTION, region="市级"), "103"),
    (Query(question=QUESTION, document_ids=("103",)), "103"),
    (Query(question="根据《市级花台修缮指南》，申请材料有哪些？"), "103"),
    (Query(question="那申请材料呢？", history=("市级花台修缮要多久？",)), "103"),
    (Query(question="荷塘区" + QUESTION), "105"),
    (Query(question="那申请材料呢？", history=("荷塘区花台修缮要多久？",)), "105"),
])
def test_explicit_or_inherited_scope_wins(request_query, expected):
    result = Workbench((CITY, LOCAL), today=TODAY).ask(request_query)
    assert result.answer.verified
    assert {c.document_id for c in result.answer.claims} == {expected}


@pytest.mark.parametrize("query", [
    Query(question="市级" + QUESTION),
    Query(question="那申请材料呢？", history=("市级花台修缮要多久？",)),
])
def test_explicit_city_also_matches_a_citywide_policy_with_blank_region(query):
    city = policy("103", "", "施工图")
    result = Workbench((city, LOCAL), today=TODAY).ask(query)
    assert result.answer.verified and "施工图" in result.answer.answer
    assert {c.document_id for c in result.answer.claims} == {"103"}


@pytest.mark.parametrize("other", [
    policy("105", "荷塘区", "施工图"),
    policy("105", "荷塘区", "预算表", effective_from=date(2027, 1, 1)),
    policy("105", "荷塘区", "预算表", effective_to=PAST, status="EXPIRED"),
    policy("105", "荷塘区", "预算表", service_item="花坛扩建"),
    policy("105", "荷塘区", "预算表", applicable_object="企业"),
])
def test_identical_or_inapplicable_local_policy_keeps_city_answer(other):
    result = Workbench((CITY, other), today=TODAY).ask(Query(question="个人" + QUESTION))
    assert result.answer.verified and "施工图" in result.answer.answer
    assert {c.document_id for c in result.answer.claims} == {"103"}


def test_disclosing_a_district_difference_requires_access_to_that_policy():
    hidden = policy("105", "荷塘区", "预算表", visibility="restricted", roles=("staff",))
    bench = Workbench((CITY, hidden), today=TODAY)
    staff = Principal(user_id="jia", roles=("staff",), regions=("荷塘区",))
    query = Query(question=QUESTION)
    assert bench.ask(query, staff).answer.reason_code == "MISSING_REGION"
    for actor in (Principal(), staff.model_copy(update={"regions": ("荷西区",)})):
        result = bench.ask(query, actor)
        assert result.answer.verified and "施工图" in result.answer.answer
        assert "荷塘区" not in result.model_dump_json() and "预算表" not in result.model_dump_json()


def test_cached_city_answer_is_rechecked_against_current_visible_district_rules():
    query = Query(question=QUESTION)
    payload = Workbench((CITY,), today=TODAY).ask(query).model_dump(mode="json")
    hidden = policy("105", "荷塘区", "预算表", visibility="restricted", roles=("staff",))
    docs = CITY, hidden
    view = Snapshot.build("", docs, Workbench(docs, today=TODAY))
    hit = view.checked_hit(payload, query, Principal(), TODAY, None)
    assert hit and hit.answer.verified and hit.cache_status == "hit"
    staff = Principal(user_id="jia", roles=("staff",), regions=("荷塘区",))
    assert view.checked_hit(payload, query, staff, TODAY, None) is None


def test_each_requested_day_uses_only_the_effective_local_revision():
    revision = policy("106", "荷塘区", "施工图", document_family_id="105", supersedes="105",
                      document_version="2", effective_from=date(2026, 1, 1))
    bench = Workbench((CITY, LOCAL, revision), today=TODAY)
    assert bench.ask(Query(question=QUESTION)).answer.verified
    assert bench.ask(Query(question=QUESTION, as_of=PAST)).answer.reason_code == "MISSING_REGION"
    comparison = bench.ask(Query(question=QUESTION, compare_dates=(PAST, TODAY)))
    assert comparison.answer.reason_code == "MISSING_REGION"
    assert not comparison.retrieval.context


@pytest.mark.parametrize("region", ["市级", "荷塘区"])
def test_each_comparison_day_prefers_its_own_region_and_applicant(region):
    general = policy("103", region, "施工图", applicable_object="不限")
    personal = policy("105", "荷塘区", "预算表", effective_from=date(2026, 1, 1),
                      applicable_object="个人", visibility="restricted", roles=("staff",))
    staff = Principal(user_id="jia", roles=("staff",), regions=("荷塘区",))
    result = Workbench((general, personal), today=TODAY).ask(
        Query(question="荷塘区个人" + QUESTION, compare_dates=(PAST, TODAY)), staff,
    )
    docs = eligibility.eligible((general.document, personal.document), staff, result.plan, TODAY)
    assert docs == (general.document, personal.document)
    assert eligibility.eligible_on(docs, result.plan, PAST) == (general.document,)
    assert eligibility.eligible_on(docs, result.plan, TODAY) == (personal.document,)
