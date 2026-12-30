from datetime import date
from hashlib import sha256
from threading import Event
from unittest.mock import Mock

import pytest
from rag_app.core.models import (
    Block,
    Document,
    Locator,
    Options,
    Parsed,
    Principal,
    Query,
)
from rag_app.core.pipeline import Workbench
from rag_app.core.vectors import LocalEmbedder, LocalVectorStore

TODAY = date(2026, 3, 1)
CIVIC = Query(question="云溪区屋顶绿化的申请材料有哪些？")
EQUIPMENT = Query(question="AB-19 的额定电压是多少？", domain="equipment")
STAFF = Principal(user_id="lin", roles=("staff",), departments=("项目处",), regions=("云溪区",))


def parsed(domain="civic", *, text=None, **fields):
    civic = domain == "civic"
    text = text or ("屋顶绿化申请材料为施工图。" if civic else "AB-19 额定电压为 24 V。")
    info = {
        "domain": domain, "document_id": f"{domain}-doc", "document_family_id": f"{domain}-series",
        "document_number": "晴服〔2024〕85号" if civic else "M-06", "document_version": "v1",
        "title": "屋顶绿化办理指南" if civic else "仪表安装指南", "source_hash": sha256(text.encode()).hexdigest(),
        "region": "云溪区", "service_item": "屋顶绿化" if civic else "", "effective_from": date(2024, 2, 1),
    }
    block = Block(block_id="a1", original_text=text, locator=Locator(page_number=1))
    return Parsed(document=Document(**(info | fields)), blocks=(block,))


def test_both_profiles_use_the_same_index_without_cross_domain_hits():
    bench = Workbench((parsed(), parsed("equipment")), today=TODAY)
    identifiers = set()
    for query, quote in [(CIVIC, "施工图"), (EQUIPMENT, "24 V")]:
        result = bench.ask(query)
        assert result.answer.status == "answered" and result.answer.verified
        claim, = result.answer.claims
        assert quote in claim.original_quote and quote in result.answer.answer
        assert claim.locator.page_number == 1 and claim.effective_date == TODAY
        assert claim.citation_id in result.answer.citations
        for branch in ("dense", "bm25", "fused"):
            assert [row["document_id"] for row in result.retrieval.trace[branch]] == [f"{query.domain}-doc"]
        times = result.timings_ms
        assert 0 <= times["generate"] + times["verify"] <= times["generation_total"]
        assert times["generation_total"] <= times["first_verified"] <= times["total"]
        assert "ttft" not in times
        identifiers.update((result.request_id, result.trace_id, result.run_id))
    assert len(identifiers) == 6


def test_duplicate_document_id_is_ambiguous_even_for_different_versions():
    with pytest.raises(ValueError):
        Workbench((parsed(), parsed(document_version="v2")))


def test_ambiguous_block_id_cannot_be_used_for_citations():
    doc = parsed()
    duplicate = Block(block_id="a1", original_text="另一段内容。")
    with pytest.raises(ValueError):
        Workbench((doc.model_copy(update={"blocks": (*doc.blocks, duplicate)}),))


def test_unreviewed_content_is_never_indexed():
    pending = parsed(status="PENDING_REVIEW")
    flagged = parsed("equipment").model_copy(update={"needs_review": True})
    bench = Workbench((pending, flagged), today=TODAY)
    assert bench.chunks == ()
    for query in (CIVIC, EQUIPMENT):
        result = bench.ask(query)
        assert not result.retrieval.candidates and not result.answer.claims


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
@pytest.mark.parametrize("verify", [True, False])
def test_document_acl_applies_to_every_request_and_stage(query, verify):
    restricted = parsed(query.domain, visibility="restricted", roles=("staff",),
                        departments=("项目处",), title="内部条文")
    query = query.model_copy(update={"document_ids": (restricted.document.document_id,)})
    bench = Workbench((restricted,), today=TODAY, options=Options(verify=verify, version_filter=verify))
    assert bench.ask(query, STAFF).answer.status == "answered"
    for actor in (
        Principal(), STAFF.model_copy(update={"roles": ("admin",)}),
        STAFF.model_copy(update={"departments": ("财务处",)}),
        STAFF.model_copy(update={"regions": ("石桥区",)}),
    ):
        denied = bench.ask(query, actor)
        assert denied.answer.status == "refused"
        assert not denied.retrieval.candidates and not denied.retrieval.context
        assert "内部条文" not in denied.model_dump_json()
    assert bench.ask(query, STAFF).answer.status == "answered"


def test_missing_location_takes_precedence_over_conflicting_local_documents():
    other = parsed(text="申请材料为地形图。", document_id="other", document_family_id="different")
    bench = Workbench((parsed(), other), today=TODAY)
    unclear = bench.ask(Query(question="屋顶绿化申请材料有哪些？"))
    assert (unclear.answer.status, unclear.answer.reason_code) == ("clarify", "MISSING_REGION")
    conflict = bench.ask(CIVIC)
    assert (conflict.answer.status, conflict.answer.reason_code) == ("refused", "CONFLICT")
    assert not unclear.retrieval.context and not conflict.retrieval.context


def test_missing_service_clarifies_but_an_uncovered_topic_cannot_borrow_a_common_noun():
    bench = Workbench((parsed(),), today=TODAY)
    missing = bench.ask(Query(question="云溪区需要哪些申请材料？"))
    assert (missing.answer.status, missing.answer.reason_code) == ("clarify", "MISSING_SERVICE")
    unknown = bench.ask(Query(question="云溪区公园整修是否需要施工图？"))
    assert (unknown.answer.status, unknown.answer.reason_code) == ("refused", "UNCOVERED")
    assert not unknown.retrieval.context
    named = bench.ask(Query(question="根据《屋顶绿化办理指南》，申请材料有哪些？"))
    assert named.answer.verified and "施工图" in named.answer.answer


def test_versions_are_checked_before_search_and_again_for_each_compared_date():
    old = parsed(status="DEPRECATED", effective_to=date(2025, 5, 31))
    new = parsed(text="屋顶绿化申请材料为平面图。", document_id="revision", document_version="v2",
                 effective_from=date(2025, 6, 1), supersedes="civic-doc")
    bench = Workbench((old, new), today=TODAY)
    previous = date(2025, 5, 31)
    for day, expected in [(previous, "civic-doc"), (TODAY, "revision")]:
        result = bench.ask(CIVIC.model_copy(update={"as_of": day}))
        assert {hit.chunk.document.document_id for hit in result.retrieval.candidates} == {expected}
        assert {claim.document_id for claim in result.answer.claims} == {expected}
    both = bench.ask(CIVIC.model_copy(update={"compare_dates": (previous, TODAY)}))
    assert {(claim.document_id, claim.effective_date) for claim in both.answer.claims} == {
        ("civic-doc", previous), ("revision", TODAY),
    }
    unclear = bench.ask(Query(question="云溪区屋顶绿化历史政策申请材料有哪些？"))
    assert unclear.answer.reason_code == "MISSING_TIME" and not unclear.retrieval.context
    historical = bench.ask(Query(question="云溪区屋顶绿化2025年5月1日历史政策申请材料有哪些？"))
    assert historical.answer.verified and "施工图" in historical.answer.answer
    pinned = bench.ask(CIVIC.model_copy(update={"document_ids": ("civic-doc",)}))
    assert pinned.answer.reason_code == "UNCOVERED" and not pinned.retrieval.context
    assert Workbench((old,), today=TODAY).ask(CIVIC).answer.reason_code == "REPEALED"


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
def test_offline_baseline_cannot_revive_replaced_document_or_widen_missing_id(query):
    old = parsed(query.domain, document_id="prior")
    new = parsed(query.domain, document_version="v2", effective_from=TODAY, supersedes="prior")
    options = Options(understand=False, verify=False, version_filter=False, strategy="window", mode="dense")
    bench = Workbench((old, new), today=TODAY, options=options)
    assert {hit.chunk.document.document_id for hit in bench.ask(query).retrieval.candidates} == {
        new.document.document_id,
    }
    for ids in [("prior",), ("absent", new.document.document_id)]:
        result = bench.ask(query.model_copy(update={"document_ids": ids}))
        assert not result.retrieval.candidates and result.answer.status == "refused"


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
def test_absent_named_source_or_page_cannot_be_replaced_by_similar_evidence(query):
    generator = Mock()
    bench = Workbench((parsed(query.domain),), today=TODAY, generator=generator)
    for request in (
        query.model_copy(update={"question": "根据《另一份指南》" + query.question}),
        query.model_copy(update={"page_number": 2}),
    ):
        result = bench.ask(request)
        assert (result.answer.status, result.answer.reason_code) == ("refused", "UNCOVERED")
        assert not result.retrieval.context
    generator.assert_not_called()


def test_injected_calendar_is_required_to_verify_a_workday_deadline():
    doc = parsed(text="受理后2个工作日办结，受理日不计入。")
    question = Query(question="云溪区屋顶绿化2026年3月1日受理，最晚哪天办结？")
    assert Workbench((doc,), today=TODAY).ask(question).answer.reason_code == "CALENDAR_UNAVAILABLE"
    calendar = {date(2026, 3, 2): True, date(2026, 3, 3): False, date(2026, 3, 4): True}
    result = Workbench((doc,), today=TODAY, calendar=calendar).ask(question)
    assert result.answer.verified and result.answer.calculations[0]["result"] == "2026-03-04"


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
def test_embedding_rewrite_and_rerank_outages_fall_back_to_authorized_lexical_hits(query):
    private = parsed(query.domain, document_id="secret", visibility="restricted", roles=("staff",))
    embedder = Mock(wraps=LocalEmbedder())
    ranker = Mock()
    ranker.rank.side_effect = OSError
    bench = Workbench((parsed(query.domain), private), today=TODAY, options=Options(rerank=True),
                      embedder=embedder, ranker=ranker, rewriter=Mock(side_effect=TimeoutError))
    embedder.embed.side_effect = TimeoutError
    result = bench.ask(query)
    assert result.answer.verified and result.plan.variants == (query.question,)
    assert {"DENSE_TIMEOUT", "RERANK_FAILED"}.issubset(result.retrieval.degraded)
    assert "secret" not in result.model_dump_json()


def test_out_of_scope_vector_result_is_discarded_before_reranking():
    private = parsed(document_id="secret", visibility="restricted", roles=("staff",),
                     text="屋顶绿化申请材料为内部审批单。")
    store = Mock(wraps=LocalVectorStore())
    ranker = Mock()
    bench = Workbench((parsed(), private), today=TODAY, vector_store=store,
                      options=Options(rerank=True), ranker=ranker)
    hidden_id = next(c.chunk_id for c in bench.chunks if c.document.document_id == "secret")
    store.search.return_value = [(hidden_id, 1.0)]
    ranker.rank.side_effect = lambda question, rows: ([{**r, "rerank_score": 1.0} for r in rows], None)
    result = bench.ask(CIVIC)
    assert "DENSE_FAILED" in result.retrieval.degraded
    assert result.answer.verified and "施工图" in result.answer.answer
    assert hidden_id not in result.model_dump_json()
    assert all(r["chunk_id"] != hidden_id for r in ranker.rank.call_args.args[1])


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
def test_total_retrieval_failure_is_never_counted_as_a_refusal(query):
    store = Mock(wraps=LocalVectorStore())
    store.search.side_effect = ConnectionError
    generator = Mock()
    result = Workbench((parsed(query.domain),), today=TODAY, vector_store=store, generator=generator,
                       options=Options(mode="dense")).ask(query)
    assert (result.answer.status, result.answer.reason_code) == ("system_error", "RETRIEVAL_FAILED")
    assert "first_verified" not in result.timings_ms
    generator.assert_not_called()


@pytest.mark.parametrize("query", [CIVIC, EQUIPMENT])
def test_generation_failure_cannot_escape_as_an_answer_or_refusal(query):
    result = Workbench((parsed(query.domain),), today=TODAY, generator=Mock(side_effect=ConnectionError)).ask(query)
    assert (result.answer.status, result.answer.reason_code) == ("system_error", "GENERATION_FAILED")
    assert not result.answer.claims and "first_verified" not in result.timings_ms


def test_generation_deadline_does_not_wait_for_a_stalled_provider():
    release = Event()
    entered = Event()
    completed = Event()

    def stalled(plan, context):
        entered.set()
        release.wait(timeout=3)
        completed.set()

    bench = Workbench((parsed(),), today=TODAY, generator=stalled, options=Options(generation_ms=100))
    try:
        result = bench.ask(CIVIC)
        assert entered.is_set() and not completed.is_set()
        assert (result.answer.status, result.answer.reason_code) == ("system_error", "GENERATION_TIMEOUT")
        assert "first_verified" not in result.timings_ms
    finally:
        release.set()
    assert completed.wait(timeout=3)


def test_one_effective_day_controls_city_fallback_and_claim_dates():
    earlier = date(2025, 4, 7)
    city = parsed(region="市级", status="DEPRECATED", effective_to=date(2025, 12, 31))
    future = parsed(document_id="future", effective_from=date(2026, 1, 1))
    result = Workbench((city, future), today=earlier).ask(Query(question="屋顶绿化申请材料有哪些？"))
    assert result.plan.query.region == "市级"
    assert {(c.document_id, c.effective_date) for c in result.answer.claims} == {("civic-doc", earlier)}


def test_even_a_previously_verified_answer_is_untrusted_in_another_scope():
    restricted = parsed(document_id="secret", visibility="restricted", roles=("staff",),
                        text="屋顶绿化申请材料为内部审批单。")
    previous = Workbench((restricted,), today=TODAY).ask(CIVIC, STAFF)
    assert previous.answer.verified and "内部审批单" in previous.answer.answer
    generator = Mock(return_value=previous.answer)
    bench = Workbench((parsed(), restricted), today=TODAY, generator=generator,
                      options=Options(verify=False, version_filter=False))
    result = bench.ask(CIVIC)
    assert result.answer.status == "refused"
    assert "内部审批单" not in result.model_dump_json()
    generator.assert_called_once()


def test_every_named_source_must_contribute_when_the_budget_is_too_small():
    other = parsed("equipment", document_id="supplement", document_family_id="supplement-series",
                   document_number="M-09", title="仪表补充说明", text="AB-19 的额定电压为 24 V。")
    question = Query(question="根据《仪表安装指南》和《仪表补充说明》，AB-19 的额定电压是多少？", domain="equipment")
    docs = (parsed("equipment"), other)
    full = Workbench(docs, today=TODAY).ask(question)
    assert {c.document_id for c in full.answer.claims} == {"equipment-doc", "supplement"}
    limited = Workbench(docs, today=TODAY, options=Options(final_k=1)).ask(question)
    assert limited.answer.status == "refused" and len(limited.retrieval.context) == 1


def test_one_title_can_cover_separate_applicants_but_a_wrong_id_or_number_cannot():
    individual = parsed(applicable_object="个人")
    company = parsed(document_id="company", document_family_id="company-rules", applicable_object="企业",
                     text="屋顶绿化申请材料为盖章函。", document_number="晴服〔2024〕86号")
    bench = Workbench((individual, company), today=TODAY)
    question = "根据《屋顶绿化办理指南》，企业的申请材料有哪些？"
    result = bench.ask(Query(question=question))
    assert result.answer.verified and "盖章函" in result.answer.answer
    assert {c.document_id for c in result.answer.claims} == {"company"}
    for source in ("晴服〔2024〕85号", "civic-doc"):
        wrong = bench.ask(Query(question=f"根据{source}和《屋顶绿化办理指南》，企业的申请材料有哪些？"))
        assert wrong.answer.status == "refused" and not wrong.retrieval.context


def test_refresh_only_embeds_the_added_document_and_preserves_previous_reads():
    embedder = Mock(wraps=LocalEmbedder())
    first = parsed()
    old = Workbench((first,), today=TODAY, embedder=embedder)
    embedder.reset_mock()
    added = parsed("equipment")
    new = old.refresh((first, added))
    assert [text for call in embedder.embed.call_args_list for text in call.args[0]] == [
        c.search_text or c.text for c in new.chunks if c.document.domain == "equipment"
    ]
    embedder.reset_mock()
    replay = new.refresh((first, added))
    embedder.embed.assert_not_called()
    assert old.ask(CIVIC).answer.verified and not old.ask(EQUIPMENT).retrieval.candidates
    assert replay.ask(CIVIC).answer.verified and replay.ask(EQUIPMENT).answer.verified


def test_refresh_rebinds_visibility_review_and_status_without_mutating_old_index():
    public = Workbench((parsed(),), today=TODAY)
    restricted = parsed(visibility="restricted", roles=("staff",), departments=("项目处",))
    scoped = public.refresh((restricted,))
    assert not scoped.ask(CIVIC).retrieval.context
    assert scoped.ask(CIVIC, STAFF).answer.verified
    hidden = scoped.refresh((restricted.model_copy(update={"needs_review": True}),))
    assert not hidden.chunks and not hidden.ask(CIVIC, STAFF).retrieval.candidates
    expired = parsed(status="EXPIRED", effective_to=date(2025, 12, 31))
    retired = hidden.refresh((expired,))
    assert retired.ask(CIVIC).answer.reason_code == "REPEALED"
    assert public.ask(CIVIC).answer.verified


@pytest.mark.parametrize("status", ["EXPIRED", "DEPRECATED"])
def test_a_lapsed_version_does_not_prove_formal_repeal(status):
    cutoff = date(2025, 12, 31)
    catalog = Workbench((parsed(status=status, effective_to=cutoff),), today=TODAY)
    historical = catalog.ask(CIVIC.model_copy(update={"as_of": cutoff})).answer
    assert historical.verified and historical.citations
    refusal = catalog.ask(CIVIC).answer
    assert (refusal.status, refusal.reason_code) == ("refused", "REPEALED")
    assert "失效" in refusal.answer and "废止" not in refusal.answer
    assert not refusal.claims and not refusal.citations


def test_stale_and_rebound_refreshes_are_rejected_without_corrupting_the_index():
    bench = Workbench((parsed(),), today=TODAY)
    for snapshot in ((), (parsed(text="替换内容"),), (parsed(document_version="v2"),)):
        with pytest.raises(ValueError):
            bench.refresh(snapshot)
    assert "施工图" in bench.ask(CIVIC).answer.answer


def test_failed_embedding_refresh_leaves_the_previous_snapshot_readable():
    embedder = Mock(wraps=LocalEmbedder())
    bench = Workbench((parsed(),), today=TODAY, embedder=embedder)
    embedder.embed.side_effect = ConnectionError
    with pytest.raises(ConnectionError):
        bench.refresh((parsed(), parsed("equipment")))
    embedder.embed.side_effect = None
    assert bench.ask(CIVIC).answer.verified
    assert not bench.ask(EQUIPMENT).retrieval.candidates


def test_service_alias_does_not_request_other_districts_or_relax_an_explicit_source():
    local = parsed(aliases=("屋顶种植", "屋顶绿化细则"), title="云溪区屋顶绿化指南")
    remote = parsed(aliases=local.document.aliases, region="晴湖区", document_id="remote",
                    document_number="晴服〔2024〕86号", document_family_id="remote-series",
                    title="晴湖区屋顶绿化指南", text="屋顶绿化申请材料为规划图。")
    bench = Workbench((local, remote), today=TODAY)
    for question in ("晴湖区屋顶种植申请材料有哪些？", "按《屋顶绿化细则》，晴湖区申请材料有哪些？"):
        result = bench.ask(Query(question=question))
        assert result.answer.verified and "规划图" in result.answer.answer
        assert {c.document_id for c in result.answer.claims} == {"remote"}
    for source in (local.document.document_number, local.document.title, local.document.document_id):
        wrong = bench.ask(Query(question=f"按{source}，晴湖区屋顶种植的申请材料？"))
        assert wrong.answer.status == "refused" and not wrong.retrieval.context


def test_application_materials_use_the_acceptance_snapshot_and_never_fall_back_on_conflicting_dates():
    old = parsed(status="DEPRECATED", effective_to=date(2025, 4, 30), text="申请材料为施工图。")
    new = parsed(document_id="revision", document_version="v2", effective_from=date(2025, 5, 1),
                 supersedes=old.document.document_id, text="申请材料为平面图。")
    bench = Workbench((old, new), today=TODAY)
    for day, expected in ((date(2025, 4, 30), old), (date(2025, 5, 1), new)):
        result = bench.ask(Query(question=f"云溪区在{day}受理屋顶绿化，应当提交什么？"))
        assert result.answer.verified and not result.answer.calculations
        assert {(c.document_id, c.effective_date) for c in result.answer.claims} == {
            (expected.document.document_id, day),
        }
    conflict = bench.ask(Query(question="云溪区屋顶绿化2025-04-30受理或2025-05-02受理，申请材料有哪些？"))
    assert conflict.answer.reason_code == "MISSING_TIME" and not conflict.retrieval.context


def test_unknown_person_cannot_be_answered_with_workday_rules():
    bench = Workbench((parsed(text="受理后八个工作日办结。"),), today=TODAY)
    result = bench.ask(Query(question="云溪区屋顶绿化的审批人员姓名是什么？"))
    assert result.answer.reason_code == "UNCOVERED" and not result.answer.claims


@pytest.mark.parametrize("question", ["工作人员叫什么名字", "审批人姓名和办理时限是什么", "经办人是谁"])
def test_workday_records_are_not_a_source_for_personnel_identity(question):
    bench = Workbench((parsed(text="受理后3个工作日办结。"),), today=TODAY)
    result = bench.ask(Query(question=f"云溪区屋顶绿化{question}？"))
    assert result.answer.reason_code == "UNCOVERED" and not result.answer.claims


def test_a_real_named_contact_field_remains_answerable():
    bench = Workbench((parsed(text="经办人姓名为测试员甲。"),), today=TODAY)
    answer = bench.ask(Query(question="云溪区屋顶绿化经办人是谁？")).answer
    assert answer.verified and "测试员甲" in answer.answer


def test_alias_cannot_stand_in_for_an_explicit_title_in_another_region():
    local = parsed(title="云溪区屋顶绿化指南")
    neighbor = parsed(aliases=(local.document.title,), region="晴湖区", document_id="other",
                      title="晴湖区屋顶绿化指南", document_family_id="west")
    result = Workbench((local, neighbor), today=TODAY).ask(
        Query(question="根据《云溪区屋顶绿化指南》，晴湖区的申请材料有哪些？")
    )
    assert result.answer.status == "refused" and not result.retrieval.context
