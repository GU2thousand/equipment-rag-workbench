from datetime import date
from threading import Barrier, Event
from unittest.mock import Mock

import numpy as np
import pytest
from rag_app.core.chunking import chunks
from rag_app.core.eligibility import eligible
from rag_app.core.models import (
    Block,
    Chunk,
    Document,
    Locator,
    Options,
    Parsed,
    Plan,
    Principal,
    Query,
)
from rag_app.core.pipeline import Workbench
from rag_app.core.query import understand
from rag_app.core.retrieval import SearchIndex
from rag_app.core.vectors import LocalEmbedder, LocalVectorStore, unit_vectors
from rag_app.embedding import Embedder
from rag_app.rerank import Reranker


def document(ident="guide", **values):
    return Document(
        document_id=ident, document_family_id=ident, source_hash="a" * 64,
        document_number=ident, document_version="1", title="指南", **values,
    )


def chunk(ident, text, doc=None, **values):
    return Chunk(chunk_id=ident, block_id=ident, document=doc or document(), text=text, **values)


def test_local_vectors_are_repeatable_and_cosine_ranks_only_supplied_ids():
    texts = ["场地申请", "餐饮服务", "场地申请"]
    chunks = tuple(chunk(str(i), text) for i, text in enumerate(texts))
    vectors = unit_vectors(LocalEmbedder(), texts)
    assert vectors.shape == (3, 1024) and vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-6)
    np.testing.assert_array_equal(vectors, unit_vectors(LocalEmbedder(), texts))
    store = LocalVectorStore()
    store.build(chunks, vectors)
    assert store.search(vectors[0], (), 1, 200) == []
    assert store.search(vectors[0], ("1", "2"), 1, 200)[0][0] == "2"
    assert store.search(vectors[0], ("2", "0"), 1, 200)[0][0] == "0"


@pytest.mark.parametrize("bad", [
    [[0] * 1024], [[1] * 1023], [[1] * 1024] * 2, [["1"] * 1024],
    [[float("inf")] * 1024], [[float("nan")] * 1024],
])
def test_malformed_embedding_response_is_rejected(bad):
    provider = Mock()
    provider.embed.return_value = bad
    with pytest.raises(ValueError):
        unit_vectors(provider, ["问句"])


def request(text, *variants, **options):
    query = Query(question=text, **options)
    return Plan(query=query, normalized=text, variants=(text, *variants))


def test_rank_trace_and_bm25_statistics_ignore_ineligible_documents():
    public = document()
    restricted = document("private", visibility="restricted")
    permitted = (chunk("one", "场地申请", public), chunk("two", "场地变更", public))
    hidden = tuple(chunk(f"h{i}", "场地申请", restricted) for i in range(12))
    options = Options(top_k=1)
    first = SearchIndex(permitted).search(request("场地申请"), (public,), options)
    full = SearchIndex((*hidden, *permitted)).search(request("场地申请"), (public,), options)
    assert first.trace == full.trace
    for key in ("dense", "bm25", "fused"):
        row, = full.trace[key]
        assert (row["chunk_id"], row["document_id"], row["rank"]) == ("one", "guide", 1)
    assert full.candidates[0].score == pytest.approx(2 / 61)
    assert full.trace["reranked"] == [] and not full.degraded
    assert set(full.timings_ms) >= {"dense", "bm25", "rrf", "rerank", "context"}


def test_both_branches_receive_version_and_location_scope_before_ranking():
    current, alternate = document(), document("other")
    authorized = chunk("allowed", "办理时限", current, locator=Locator(page_number=2))
    hidden = (
        chunk("page", "办理时限", current, locator=Locator(page_number=1, page_range=(1, 2))),
        chunk("uncertain", "办理时限", current, locator=Locator(page_range=(1, 2))),
        chunk("doc", "办理时限", alternate, locator=Locator(page_number=2)),
        chunk("slide", "办理时限", current, locator=Locator(slide_number=2)),
    )
    store = Mock(wraps=LocalVectorStore())
    index = SearchIndex((*hidden, authorized), vector_store=store)
    plan = request("办理时限", page_number=2, document_ids=("guide",))
    result = index.search(plan, (current, alternate), Options(top_k=1))
    assert store.search.call_args.args[1] == ("allowed",)
    assert result.trace["bm25"][0]["chunk_id"] == "allowed"
    assert result.trace["dense"][0]["chunk_id"] == "allowed"
    stale = current.model_copy(update={"source_hash": "e" * 64, "document_version": "2"})
    assert not index.search(plan, (stale,), Options()).candidates
    assert not index.search(plan, (), Options()).candidates
    assert store.search.call_count == 1


def test_each_variant_can_contribute_to_final_evidence():
    rows = (chunk("food", "餐饮"), chunk("field", "场地"))
    result = SearchIndex(rows).search(request("场地", "餐饮"), (document(),), Options(mode="bm25"))
    assert {h.chunk.chunk_id for h in result.candidates} == {"field", "food"}
    assert [v["bm25"][0]["chunk_id"] for v in result.trace["variants"]] == ["field", "food"]
    assert result.trace["dense"] == []


def test_compared_district_rows_outside_global_top_k_reach_the_actual_answer():
    sources = []
    for key, district, form in (("east", "河东区", "蓝表"), ("west", "河西区", "绿表")):
        doc = document(key, region=district, service_item="阅览室预约", effective_from=date(2025, 1, 1))
        blocks = []
        for i in range(4 if key == "east" else 1):
            values = ("首次申请", form) if i == 0 else ("信息变更", f"河东区阅览室预约首次申请材料复印件{i}")
            blocks.append(Block(
                block_id=f"r{i}", kind="table_row", original_text=" | ".join(values),
                headers=("项目", "申请材料"), cells=values,
                locator=Locator(table_id="guidance", row=i + 2),
            ))
        sources.append(Parsed(document=doc, blocks=tuple(blocks)))
    options = Options(strategy="row", mode="bm25", top_k=2, final_k=2, rerank=True)
    result = Workbench(tuple(sources), options=options, today=date(2026, 2, 1)).ask(
        Query(question="河东区和河西区的阅览室预约，首次申请材料分别是什么？"),
    )
    assert result.plan.entities["region"] == ("河东区", "河西区")
    trace = result.retrieval.trace
    assert {row["document_id"] for row in trace["bm25"]} == {"east"}
    assert {row["document_id"] for row in trace["fused"]} == {"east", "west"}
    assert {e.chunk.cells for e in result.retrieval.context} == {("首次申请", "蓝表"), ("首次申请", "绿表")}
    assert result.answer.verified
    assert {(c.document_id, c.value) for c in result.answer.claims} == {("east", "蓝表"), ("west", "绿表")}


@pytest.mark.parametrize("location", ["page_number", "slide_number"])
def test_exception_location_recovers_the_original_note_independently_of_the_requested_row(location):
    plan = request("首次申请的受理条件和例外情形分别是什么？").model_copy(update={
        "required": ("受理条件", "例外"),
        "entities": {"row": ("首次申请",), "exception_" + location: ("2",)},
    })
    first = Locator(table_id="t", **{location: 1})
    second = Locator(table_id="t", **{location: 2})
    note = "注：仅限本馆读者。"
    row = chunk(
        "row", f"项目 | 受理条件\n首次申请 | 持证\n{note}", locator=first,
        headers=("项目", "受理条件"), cells=("首次申请", "持证"), footnotes=(note,),
    )
    distractor = chunk("other", "注：例外情形仅适用于借阅记录。", locator=first)
    source = chunk("note", note, locator=second)
    options = Options(strategy="row", mode="bm25", top_k=2, final_k=2)
    result = SearchIndex((distractor, row, source)).search(plan, (document(),), options)
    assert {r["chunk_id"] for r in result.trace["bm25"]} == {"row", "other"}
    assert {e.chunk.chunk_id for e in result.context} == {"row", "note"}


def test_condition_question_keeps_a_physical_exception_after_a_high_scoring_title():
    plan = request("预约阅览室能否带入饮料？").model_copy(update={"intents": ("condition",)})
    rows = (
        chunk("title", "预约阅览室"), chunk("note", "注：馆内不得携带饮料。", locator=Locator(table_id="t")),
        chunk("intro", "场地介绍"),
    )
    options = Options(rerank=True, mode="dense", final_k=1)
    result = SearchIndex(rows).search(plan, (document(),), options)
    assert result.trace["reranked"][0]["chunk_id"] == "title"
    assert [e.chunk.chunk_id for e in result.context] == ["note"]


def test_a_second_copy_from_the_same_district_cannot_consume_the_other_districts_slot():
    docs = (document("blue", region="河东区"), document("copy", region="河东区"),
            document("green", region="河西区"))
    rows = tuple(chunk(f"r{i}", "申请材料为蓝表" if i < 2 else "申请材料为绿表", doc)
                 for i, doc in enumerate(docs))
    plan = request("河东区和河西区申请材料有何区别？").model_copy(update={
        "required": ("申请材料",), "entities": {"region": ("河东区", "河西区")},
    })
    result = SearchIndex(rows).search(plan, docs, Options(mode="bm25", top_k=2, final_k=2))
    assert [h["chunk_id"] for h in result.trace["bm25"]] == ["r0", "r1"]
    assert {e.chunk.document.region for e in result.context} == {"河东区", "河西区"}


def test_compared_subsidy_rules_outrank_section_titles_in_both_districts():
    docs = (document("east", region="河东区"), document("west", region="河西区"))
    rows = tuple(
        c for i, doc in enumerate(docs)
        for c in (chunk(f"title{i}", f"{doc.region}补贴比例与上限", doc),
                  chunk(f"rule{i}", f"补贴按核定费用的{20 + i}%计算，最高{500 + i}元。", doc))
    )
    plan = request("河东区和河西区的补贴比例与上限各是多少？").model_copy(update={
        "required": ("补贴",), "entities": {"region": ("河东区", "河西区")}, "intents": ("compare",),
    })
    result = SearchIndex(rows).search(plan, docs, Options(mode="bm25", top_k=2, final_k=2, rerank=True))
    assert {r["chunk_id"] for r in result.trace["bm25"]} == {"title0", "title1"}
    assert {e.chunk.chunk_id for e in result.context} == {"rule0", "rule1"}


@pytest.mark.parametrize("source", ["《清障操作指南》", "排障手册", "G77"])
def test_named_source_recovers_missing_actions_outside_initial_top_k(source):
    other = document("other", domain="equipment")
    manual = document("G77", aliases=("排障手册",), domain="equipment").model_copy(update={"title": "清障操作指南"})
    distractors = tuple(chunk(f"x{i}", f"操作步骤、安全要求，{source}。", other) for i in range(15))
    actions = (chunk("safety", "安全措施：先停机并隔离。", manual), chunk("reset", "操作步骤：确认后复位。", manual))
    index = SearchIndex((*distractors, *actions))
    query = Query(question=f"{source}的操作步骤和安全要求", domain="equipment")
    options = Options(mode="bm25", final_k=2, top_k=4)
    plan = understand(query, (other, manual), options)
    assert plan.sources == ("G77",)
    result = index.search(plan, (other, manual), options)
    assert {row["document_id"] for row in result.trace["bm25"]} == {"other"}
    assert {e.chunk.chunk_id for e in result.context} == {"safety", "reset"}
    assert len(result.candidates) == 4


def test_embedding_timeout_does_not_wait_for_expired_request_or_expose_hidden_sources():
    public, private = document(), document("private", visibility="restricted")
    rows = (chunk("a", "申请材料", public), chunk("private", "申请材料", private))
    embedder = Mock(wraps=LocalEmbedder())
    index = SearchIndex(rows, embedder=embedder)
    release, completed = Event(), Event()

    def blocked(texts):
        release.wait(2)
        completed.set()
        return LocalEmbedder().embed(texts)

    embedder.embed.side_effect = blocked
    try:
        result = index.search(request("申请材料"), (public,), Options(dense_ms=20))
        assert result.degraded == ("DENSE_TIMEOUT",) and result.error is None
        assert not completed.is_set()
        assert [h.chunk.chunk_id for h in result.candidates] == ["a"]
        assert result.trace["dense"] == [] and "private" not in str(result.trace)
    finally:
        release.set()


def test_provider_returning_foreign_ids_is_rejected_without_logging_contents():
    store = Mock()
    store.search.return_value = [("foreign", .99)]
    index = SearchIndex((chunk("ok", "申请材料"),), vector_store=store)
    result = index.search(request("申请材料"), (document(),), Options())
    assert "foreign" not in str(result.trace)
    assert result.degraded == ("DENSE_FAILED",)
    assert result.context[0].chunk.chunk_id == "ok"


def test_concurrent_bm25_failure_and_complete_failure_are_distinct(monkeypatch):
    gate = Barrier(2, timeout=1)
    store = Mock(wraps=LocalVectorStore())
    index = SearchIndex((chunk("ok", "申请材料"),), vector_store=store)

    def dense(*args):
        gate.wait()
        return [("ok", .6)]

    def bm25(*args):
        gate.wait()
        raise RuntimeError("private diagnostic")

    store.search.side_effect = dense
    monkeypatch.setattr("rag_app.core.retrieval.tokenize", bm25)
    result = index.search(request("申请材料"), (document(),), Options())
    assert result.degraded == ("BM25_FAILED",) and not result.error
    assert result.context[0].chunk.chunk_id == "ok"
    assert "private" not in str(result.trace)
    store.search.side_effect = RuntimeError("private")
    monkeypatch.setattr("rag_app.core.retrieval.tokenize", Mock(side_effect=RuntimeError()))
    result = index.search(request("申请材料"), (document(),), Options())
    assert result.error == "RETRIEVAL_FAILED"
    assert not result.context and not result.candidates


def test_original_ranker_adapter_is_opt_in_and_threshold_is_traced():
    rows = (chunk("first", "办理时限"), chunk("second", "办理时限和地点"))
    index = SearchIndex(rows)
    post = Mock(return_value=Mock(status_code=200, **{"json.return_value": {
        "output": {"results": [{"index": 1, "relevance_score": .85}, {"index": 0, "relevance_score": .1}]},
        "usage": {"total_tokens": 7},
    }}))
    ranker = Reranker({
        "DASHSCOPE_API_KEY": "fixture", "RERANK_URL": "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank",
    }, post=post)
    options = Options(rerank=True, threshold=.5)
    result = index.search(request("办理时限"), (document(),), options, ranker=ranker)
    assert [row["chunk_id"] for row in result.trace["fused"]] == ["first", "second"]
    assert [row["chunk_id"] for row in result.trace["reranked"]] == ["second", "first"]
    assert [row["score"] for row in result.trace["reranked"]] == [.85, .1]
    assert [e.chunk.chunk_id for e in result.context] == ["second"]
    assert result.trace["excluded"] == [{"chunk_id": "first", "reason": "below_threshold"}]
    assert result.trace["rerank_usage"]["total_tokens"] == 7


@pytest.mark.parametrize("score", [float("nan"), float("inf"), -0.1, 1.1, True, "0.5"])
def test_invalid_rerank_scores_fall_back_to_fusion(score):
    ranker = Mock()
    ranker.rank.return_value = ([{"chunk_id": "ok", "rerank_score": score}], None)
    index = SearchIndex((chunk("ok", "申请材料"),))
    result = index.search(request("申请材料"), (document(),), Options(rerank=True), ranker=ranker)
    assert result.degraded == ("RERANK_FAILED",)
    assert result.trace["reranked"] == [] and result.context[0].chunk.chunk_id == "ok"


def test_ranker_deadline_does_not_replace_valid_fusion_with_a_late_result():
    release, completed = Event(), Event()

    def slow_rank(question, rows):
        release.wait(2)
        completed.set()
        return ([{**row, "rerank_score": .1} for row in rows], None)

    ranker = Mock()
    ranker.rank.side_effect = slow_rank
    index = SearchIndex((chunk("ok", "申请材料"),))
    try:
        result = index.search(
            request("申请材料"), (document(),), Options(rerank=True, rerank_ms=20, threshold=.9), ranker=ranker,
        )
        assert result.degraded == ("RERANK_TIMEOUT",) and not completed.is_set()
        assert result.trace["reranked"] == [] and result.context[0].chunk.chunk_id == "ok"
    finally:
        release.set()


def test_request_scope_cannot_leak_a_hidden_parent_body_through_the_hit():
    record = chunk("a", "办理时限", parent_id="p", parent_text="其他页", locator=Locator(page_number=2))
    index = SearchIndex((record,))
    result = index.search(request("办理时限", page_number=2), (document(),), Options())
    assert result.context[0].text == "办理时限"
    assert "其他页" not in result.model_dump_json()


def test_scoped_search_recovers_both_instructions_even_without_a_shared_keyword():
    guide = document("procedures", domain="equipment")
    body = tuple(chunk(f"n{i}", f"安全要求和故障处理目录，第{i}章", guide) for i in range(15))
    warning = chunk("warn", "严禁再次上电。", guide)
    action = chunk("action", "首先切断供电，随后撤离。", guide)
    plan = request("安全要求和故障处理", domain="equipment").model_copy(update={
        "sources": ("procedures",), "intents": ("multi_evidence", "process"),
        "required": ("安全", "故障"),
    })
    index = SearchIndex((*body, warning, action))
    result = index.search(plan, (guide,), Options(mode="bm25", final_k=5))
    assert all(row["chunk_id"].startswith("n") for row in result.trace["bm25"])
    assert {"warn", "action"} <= {e.chunk.chunk_id for e in result.context}


def test_enabled_local_ranker_exposes_its_identity_and_valid_scores():
    rows = (chunk("exact", "申请材料"), chunk("long", "申请材料包括表格和合同附件"))
    index = SearchIndex(rows)
    result = index.search(request("申请材料"), (document(),), Options(rerank=True))
    assert result.trace["ranker"] == "local-token-f1-v1"
    assert [h.chunk.chunk_id for h in result.candidates] == ["exact", "long"]
    assert all(0 <= h.rerank_score <= 1 for h in result.candidates)


def test_current_and_explicit_comparison_retrieve_only_applicable_versions():
    old = document(
        "old", domain="equipment", status="DEPRECATED",
        effective_from=date(2025, 1, 1), effective_to=date(2025, 12, 31),
    ).model_copy(update={"title": "保障说明"})
    new = old.model_copy(update={
        "document_id": "new", "document_version": "2", "status": "ACTIVE", "supersedes": "old",
        "effective_from": date(2026, 1, 1), "effective_to": None, "source_hash": "c" * 64,
    })
    records = tuple(
        c
        for doc in (old, new)
        for c in chunks(Parsed(document=doc, blocks=(
            Block(block_id="duration", original_text="标准期限为12个月。"),
            Block(block_id="start", original_text="起算点为启用日期。"),
        )), strategy="row")
    )
    index = SearchIndex(records)
    options = Options(strategy="row", top_k=4, final_k=4)
    for prefix, expected in (("现行", {"new"}), ("比较2025年2月1日和2026年2月1日", {"old", "new"})):
        plan = understand(
            Query(question=prefix + "《保障说明》的标准期限及起算点", domain="equipment"),
            (old, new), options,
        )
        allowed = eligible((old, new), Principal(), plan, date(2026, 3, 1))
        result = index.search(plan, allowed, options)
        assert {(e.chunk.document.document_id, e.chunk.block_id) for e in result.context} == {
            (doc, block) for doc in expected for block in ("duration", "start")
        }
        for lane in ("dense", "bm25", "fused"):
            assert {r["document_id"] for r in result.trace[lane]} == expected


def test_cross_user_scope_is_recomputed_on_each_request_and_survives_vector_failure():
    public = document(effective_from=date(2025, 1, 1))
    restricted = document(
        "private", visibility="restricted", roles=("staff",), departments=("desk",),
        region="北区", effective_from=date(2025, 1, 1),
    )
    rows = (chunk("open", "办理时限", public), chunk("hidden", "办理时限", restricted))
    store = Mock()
    store.search.side_effect = RuntimeError("not available")
    index = SearchIndex(rows, vector_store=store)
    staff = Principal(user_id="staff", roles=("staff",), departments=("desk",), regions=("北区",))
    query = request("办理时限")
    for principal in (staff, Principal(), staff.model_copy(update={"regions": ("西区",)}),
                      staff.model_copy(update={"departments": ("other",)}),
                      staff.model_copy(update={"roles": ("visitor",)})):
        allowed = eligible((public, restricted), principal, query, date(2026, 1, 1))
        result = index.search(query, allowed, Options())
        expected = {"open", "hidden"} if principal == staff else {"open"}
        assert set(store.search.call_args.args[1]) == expected
        assert {r["chunk_id"] for r in result.trace["bm25"]} == expected
        assert {e.chunk.chunk_id for e in result.context} == expected
        assert result.degraded == ("DENSE_FAILED",)


def test_bm25_deadline_remains_independent_and_dense_ranking_survives(monkeypatch):
    ready, release, completed = Event(), Event(), Event()
    store = Mock()
    index = SearchIndex((chunk("a", "申请材料"),), vector_store=store)

    def lexical(*args):
        ready.set()
        release.wait(2)
        completed.set()
        return ("申请材料",)

    def dense(*args):
        assert ready.wait(1)
        return [("a", 1.0)]

    store.search.side_effect = dense
    monkeypatch.setattr("rag_app.core.retrieval.tokenize", lexical)
    try:
        result = index.search(request("申请材料"), (document(),), Options(bm25_ms=20))
        assert result.degraded == ("BM25_TIMEOUT",)
        assert result.context[0].chunk.chunk_id == "a" and not completed.is_set()
    finally:
        release.set()


def test_clerical_ordering_words_do_not_cover_an_independent_safety_action():
    guide = document("guide", domain="equipment")
    intro = tuple(chunk(f"front{i}", f"安全要求和操作步骤：首先核对登记资料{i}。", guide) for i in range(14))
    interlock = chunk("interlock", "严禁合闸。", guide)
    shutdown = chunk("shutdown", "立即停机，切断供电并撤离。", guide)
    plan = request("安全要求和操作步骤", domain="equipment").model_copy(update={
        "sources": ("guide",), "intents": ("multi_evidence", "process"),
        "required": ("安全", "操作步骤"),
    })
    rows = (*intro, interlock, shutdown)
    result = SearchIndex(rows).search(plan, (guide,), Options(mode="bm25", final_k=3))
    assert {"interlock", "shutdown"} <= {e.chunk.chunk_id for e in result.context}


def test_refresh_embeds_only_new_inputs_and_rebinds_exact_metadata_in_a_fresh_snapshot():
    provider = Mock(wraps=LocalEmbedder())
    before = document()
    restricted = before.model_copy(update={"visibility": "restricted", "roles": ("staff",)})
    original = (
        chunk("stable", "预约", before), chunk("updated", "场地", before, search_text="蓝色场地"),
        chunk("deleted", "撤销", before),
    )
    first = SearchIndex(original, embedder=provider)
    provider.embed.reset_mock()
    new = (
        chunk("updated", "场地", restricted, search_text="绿色场地"),
        chunk("stable", "预约", restricted), chunk("added", "报名", restricted),
    )
    second = first.refresh(new)
    provider.embed.assert_called_once_with(["绿色场地", "报名"])
    provider.embed.reset_mock()
    third = second.refresh(new)
    provider.embed.assert_not_called()
    assert not third.search(request("预约"), (before,), Options()).candidates
    current = third.search(request("预约"), (restricted,), Options())
    assert current.context[0].chunk.document == restricted
    assert current.trace["dense"][0]["chunk_id"] == "stable"
    assert current.trace["bm25"][0]["chunk_id"] == "stable"
    assert "deleted" not in str(current.trace)
    old = first.search(request("撤销"), (before,), Options())
    assert old.context[0].chunk.chunk_id == "deleted"
    assert old.context[0].chunk.document.visibility == "public"


def test_refresh_refuses_to_mutate_external_stores_or_mix_model_versions():
    original = (chunk("one", "申请材料"),)
    external = Mock()
    index = SearchIndex(original, vector_store=external)
    with pytest.raises(ValueError):
        index.refresh(original)
    assert external.build.call_count == 1
    provider = LocalEmbedder()
    local = SearchIndex(original, embedder=provider)
    provider.model = "changed"
    with pytest.raises(ValueError):
        local.refresh(original)
    assert local.search(request("申请材料"), (document(),), Options()).degraded == ("DENSE_FAILED",)


def test_existing_embedding_provider_builds_and_queries_the_same_dimension_without_network(tmp_path):
    def response(url, *, json, **kwargs):
        assert json["model"] == "text-embedding-v4" and json["dimensions"] == 1024
        data = [
            {"index": i, "embedding": [float("时限" in text), float("材料" in text)] + [0.] * 1022}
            for i, text in enumerate(json["input"])
        ]
        return Mock(status_code=200, **{"json.return_value": {"data": data}})

    post = Mock(side_effect=response)
    settings = {"DASHSCOPE_API_KEY": "fixture", "BAILIAN_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1"}
    provider = Embedder(settings, tmp_path, post=post)
    index = SearchIndex((chunk("a", "办理时限"), chunk("b", "材料清单")), embedder=provider)
    query = request("申请材料")
    assert post.call_count == 1
    index.search(query, (document(),), Options(mode="bm25"))
    assert post.call_count == 1
    result = index.search(query, (document(),), Options(mode="dense", top_k=1))
    assert post.call_count == 2 and result.context[0].chunk.chunk_id == "b"
    assert result.trace["bm25"] == [] and not result.degraded


def test_second_lane_completing_after_its_own_deadline_is_not_accepted(monkeypatch):
    done = Event()
    store = Mock()
    index = SearchIndex((chunk("a", "申请材料"),), vector_store=store)

    def slow_terms(*args):
        Event().wait(.04)
        done.set()
        return ("申请材料",)

    def dense(*args):
        assert done.wait(1)
        return [("a", .8)]

    store.search.side_effect = dense
    monkeypatch.setattr("rag_app.core.retrieval.tokenize", slow_terms)
    result = index.search(request("申请材料"), (document(),), Options(dense_ms=1400, bm25_ms=10))
    assert result.degraded == ("BM25_TIMEOUT",)
    assert result.trace["bm25"] == [] and result.trace["dense"][0]["chunk_id"] == "a"
