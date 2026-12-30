from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event

import pytest
from rag_app.core.cache import CivicCache, restore_result
from rag_app.core.models import (
    Answer,
    Chunk,
    Claim,
    Document,
    Evidence,
    Options,
    Plan,
    Principal,
    Query,
    Result,
    Retrieval,
)
from redis import Redis
from redis.exceptions import TimeoutError as RedisTimeout

USER = Principal(
    user_id="staff-user", roles=("staff",), regions=("云溪区",), departments=("服务处",)
)
QUERY = Query(question="办理需要多少天？", region="云溪区", history=("改造申请",))
CONFIG = {"version": "snapshot-d1", "model": "local:prompt-v1", "options": Options()}
LIST = {"document_ids": ["policy-1"]}


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.offline = False

    def get(self, key):
        if self.offline:
            raise RedisTimeout()
        return self.values.get(key)

    def getex(self, key, *, ex):
        return self.get(key)

    def mget(self, keys):
        return [self.get(k) for k in keys]

    def set(self, key, value, *, ex, nx=False):
        if self.offline:
            raise RedisTimeout()
        if nx and key in self.values:
            return None
        self.values[key] = value.encode() if isinstance(value, str) else value
        return True


@pytest.fixture
def redis(monkeypatch):
    server = MemoryRedis()
    monkeypatch.setattr(Redis, "from_url", lambda url, **options: server)
    return server


@pytest.fixture
def cache(redis):
    return CivicCache("test-adapter")


@pytest.fixture
def payload():
    doc = Document(
        document_id="policy-1",
        document_family_id="guide",
        document_number="试字01",
        document_version="v1",
        source_hash="a" * 64,
        title="改造指南",
        region="云溪区",
        visibility="restricted",
        roles=("staff",),
        departments=("服务处",),
        effective_from=date(2025, 1, 1),
    )
    chunk = Chunk(chunk_id="item", block_id="section", document=doc, text="五个工作日")
    claim = Claim(
        claim_id="fact",
        document_id=doc.document_id,
        document_number=doc.document_number,
        document_version=doc.document_version,
        chunk_id=chunk.chunk_id,
        original_quote=chunk.text,
        text=chunk.text,
        citation_id="source",
    )
    return Result(
        request_id="old-request",
        trace_id="old-trace",
        run_id="old-run",
        plan=Plan(query=QUERY, normalized=QUERY.question, variants=(QUERY.question,)),
        retrieval=Retrieval(
            context=(Evidence(citation_id="source", chunk=chunk, text=chunk.text),),
            trace={"debug": "internal-detail"},
            timings_ms={"dense": 1.5},
        ),
        answer=Answer(
            status="answered",
            answer=chunk.text,
            claims=(claim,),
            citations=("source",),
            reason_code="OK",
            verified=True,
            usage={"private": "usage-detail"},
        ),
        timings_ms={"total": 9.8},
    ).model_dump(mode="json")


def test_only_reusable_fields_survive_an_answer_hit(cache, payload, redis):
    payload["plan"]["query"]["service_item"] = "社区改造"
    payload["plan"]["variants"].append("改写后的提问")
    payload["plan"]["rewrite_reason"] = "历史对话中含有昵称"
    assert cache.put(QUERY, USER, payload, **CONFIG)
    hit = cache.get(QUERY, USER, **CONFIG)
    response, again = restore_result(hit), restore_result(hit)
    assert response.cache_status == "hit"
    assert response.answer.verified and response.answer.answer == "五个工作日"
    assert response.plan.query == QUERY.model_copy(update={"service_item": "社区改造"})
    assert response.plan.variants == (QUERY.question,)
    assert response.retrieval.context[0].chunk.document.document_id == "policy-1"
    assert not response.timings_ms and not response.retrieval.timings_ms
    assert not response.answer.usage and not response.retrieval.trace
    for field in ("request_id", "trace_id", "run_id"):
        assert (
            len({getattr(response, field), getattr(again, field), payload[field]}) == 3
        )
    for key, raw in redis.values.items():
        assert (
            USER.user_id not in key
            and QUERY.question not in key
            and CONFIG["model"] not in key
        )
        assert all(s not in raw for s in (b"internal-detail", b"usage-detail", b"old-"))
        for text in (
            QUERY.question,
            *QUERY.history,
            "改写后的提问",
            "历史对话中含有昵称",
        ):
            assert text.encode() not in raw
    assert payload["answer"]["usage"] == {"private": "usage-detail"}


@pytest.mark.parametrize(
    "change",
    [
        {"user_id": "other-staff"},
        {"user_id": "anonymous"},
        {"roles": ("publisher",)},
        {"roles": ()},
        {"regions": ("石桥区",)},
        {"departments": ("其他部门",)},
    ],
)
def test_principal_changes_cannot_reuse_queries_or_answers(cache, payload, change):
    other = USER.model_copy(update=change)
    assert cache.put(QUERY, USER, payload, **CONFIG)
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert cache.get(QUERY, other, **CONFIG) is None
    assert cache.get(QUERY, other, kind="query", **CONFIG) is None
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == LIST
    assert cache.get(QUERY, USER, **CONFIG)["answer"]["verified"]


@pytest.mark.parametrize(
    "change",
    [
        {"question": "申请需要多少天？"},
        {"history": ()},
        {"domain": "equipment"},
        {"region": "石桥区"},
        {"as_of": date(2025, 1, 2)},
        {"compare_dates": (date(2025, 1, 1), date(2026, 1, 1))},
        {"document_ids": ("policy-1",)},
        {"service_item": "其他事项"},
        {"applicable_object": "企业"},
        {"page_number": 2},
        {"slide_number": 4},
    ],
)
def test_query_filters_cannot_share_entries(cache, change):
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert (
        cache.get(QUERY.model_copy(update=change), USER, kind="query", **CONFIG) is None
    )
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == LIST


@pytest.mark.parametrize(
    "change",
    [
        {"version": "snapshot-d2"},
        {"model": "other:prompt-v1"},
        {"model": "local:prompt-v2"},
        {"options": Options(top_k=1)},
        {"options": Options(mode="bm25")},
    ],
)
def test_snapshot_prompt_model_and_options_are_distinct(cache, payload, change):
    assert cache.put(QUERY, USER, payload, **CONFIG)
    assert cache.get(QUERY, USER, **(CONFIG | change)) is None
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    assert cache.get(QUERY, USER, **CONFIG)


@pytest.mark.parametrize(
    "change",
    [
        {"version": ""},
        {"model": "  "},
        {"kind": "trace"},
        {"options": Options(verify=False)},
        {"options": Options(version_filter=False)},
    ],
)
def test_unsafe_modes_never_cache_answers(cache, payload, change):
    assert not cache.put(QUERY, USER, payload, **(CONFIG | change))
    assert cache.get(QUERY, USER, **(CONFIG | change)) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"document_ids": ["x"], "trace": {}},
        {"document_ids": "../path"},
        {"document_ids": ["../path"]},
        {"document_ids": [1]},
        {"error": "sensitive"},
        {},
        None,
    ],
)
def test_query_entries_only_contain_document_ids(cache, bad):
    assert not cache.put(QUERY, USER, bad, kind="query", **CONFIG)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None


@pytest.mark.parametrize(
    "change",
    [
        {"status": "refused", "claims": [], "citations": []},
        {"status": "system_error", "claims": [], "citations": []},
        {"status": "clarify", "claims": [], "citations": []},
        {"verified": False},
        {"verified": "true"},
        {"verified": 1},
        {"reason_code": "ERROR"},
        {"answer": ""},
        {"claims": []},
        {"citations": ["other"]},
        {"calculations": [{"error": "details"}]},
        {"answer": "联系 staff@example.invalid"},
        {"answer": "手机号 13800000000"},
    ],
)
def test_unsafe_answer_never_reaches_redis(cache, payload, change, redis):
    payload["answer"].update(change)
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    assert not redis.values


def test_recheck_permissions_sources_and_retrieval_state(cache, payload, redis):
    assert not cache.put(QUERY, Principal(), payload, **CONFIG)
    assert not cache.put(Query(question="另一个问题"), USER, payload, **CONFIG)
    assert not cache.put(
        QUERY.model_copy(update={"region": "石桥区"}), USER, payload, **CONFIG
    )
    assert not cache.put(
        QUERY.model_copy(update={"as_of": date(2024, 1, 1)}), USER, payload, **CONFIG
    )
    retrieval = payload["retrieval"]
    retrieval["error"] = "sensitive error"
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    retrieval["error"] = None
    retrieval["degraded"] = ["timeout"]
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    retrieval["degraded"] = []
    source = retrieval["context"][0]
    hidden = source["chunk"]["document"] | {"departments": ["其他部门"]}
    source["members"] = [source["chunk"] | {"document": hidden}]
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    source["members"] = []
    source["chunk"]["document"]["synthetic"] = False
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    source["chunk"]["document"]["synthetic"] = True
    payload["answer"]["claims"][0]["document_version"] = "obsolete"
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    assert not redis.values


def test_replayed_or_damaged_value_is_a_miss(cache, redis, monkeypatch):
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == LIST
    recorded = list(redis.values.values())
    monkeypatch.setattr(redis, "mget", lambda keys: recorded)
    assert cache.get(QUERY, Principal(), kind="query", **CONFIG) is None
    assert (
        CivicCache("test-adapter", namespace="other").get(
            QUERY, USER, kind="query", **CONFIG
        )
        is None
    )
    recorded[1] = recorded[1].replace(b"policy-1", b"policy-2")
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    recorded[1] = b"not-json"
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None


def test_timeout_and_recovery_preserve_access_and_stats(cache, redis):
    assert cache.stats()["hit_rate"] == 0
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    redis.offline = True
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    assert not cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert not cache.invalidate()
    redis.offline = False
    assert cache.get(QUERY, USER, kind="query", **(CONFIG | {"version": "new"})) is None
    assert cache.get(QUERY, Principal(), kind="query", **CONFIG) is None
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == LIST
    assert cache.stats() == {
        "hits": 1,
        "misses": 3,
        "writes": 1,
        "invalidations": 0,
        "errors": 3,
        "rejected": 0,
        "hit_rate": 0.25,
    }


def test_parallel_reads_have_independent_values_and_counters(cache):
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    with ThreadPoolExecutor(max_workers=8) as pool:
        hits = list(
            pool.map(
                lambda _: cache.get(QUERY, USER, kind="query", **CONFIG), range(64)
            )
        )
    hits[0]["document_ids"].clear()
    assert hits[1:] == [LIST] * 63
    assert cache.stats()["hits"] == 64
    assert cache.stats()["hit_rate"] == 1


@pytest.mark.parametrize(("principal", "expected"), [(USER, LIST), (Principal(), None)])
def test_read_timeout_belongs_only_to_the_failing_request(
    cache, redis, monkeypatch, principal, expected
):
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    waiting, resume = Event(), Event()
    read_values = redis.mget

    def overlap(keys):
        if waiting.is_set():
            raise RedisTimeout()
        waiting.set()
        assert resume.wait(timeout=5)
        return read_values(keys)

    monkeypatch.setattr(redis, "mget", overlap)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(cache.read, QUERY, principal, kind="query", **CONFIG)
        try:
            assert waiting.wait(timeout=5)
            assert cache.read(QUERY, USER, **CONFIG) == (None, True)
        finally:
            resume.set()
        assert first.result() == (expected, False)
    assert cache.stats()["errors"] == 1
    assert cache.stats()["hits"] + cache.stats()["misses"] == 2


def test_policy_rejection_does_not_signal_an_outage(cache):
    disabled = CONFIG | {"options": Options(verify=False)}
    assert cache.read(QUERY, USER, **disabled) == (None, False)
    assert cache.stats()["rejected"] == 1
    assert cache.stats()["errors"] == 0


def test_invalid_connection_does_not_abort_requests():
    cache = CivicCache("invalid")
    assert not cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    assert not cache.invalidate()
    assert cache.stats()["errors"] == 3


def test_nested_errors_and_oversized_results_are_not_stored(cache, payload, redis):
    calc = {
        "op": "deadline",
        "inputs": {"accepted_on": "2026-01-01", "workdays": 5, "include_start": False},
        "steps": [
            {"date": f"2026-01-0{i + 1}", "working": True, "count": i}
            for i in range(1, 6)
        ],
        "result": "2026-01-06",
        "unit": "日期",
        "input_source": "question",
        "rule_claim_id": "fact",
        "citation_id": "source",
        "document_id": "policy-1",
        "document_version": "v1",
        "chunk_id": "item",
        "original_quote": "五个工作日",
    }
    payload["answer"]["calculations"] = [calc | {"steps": [{"error": "private error"}]}]
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    payload["answer"]["calculations"] = [
        calc | {"steps": [{"result": {"error": "private error"}}]}
    ]
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    payload["answer"]["calculations"] = [calc]
    payload["answer"]["answer"] = "a" * (2 * 1024 * 1024)
    assert not cache.put(QUERY, USER, payload, **CONFIG)
    assert not redis.values
    payload["answer"]["answer"] = "2026-01-06"
    assert cache.put(QUERY, USER, payload, **CONFIG)
    assert cache.get(QUERY, USER, **CONFIG)["answer"]["calculations"] == [calc]


def test_invalidation_rotates_both_kinds_and_permits_refill(redis, cache, payload):
    other = CivicCache("test-adapter")
    assert cache.put(QUERY, USER, payload, **CONFIG)
    assert cache.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert other.get(QUERY, USER, **CONFIG)
    assert other.invalidate()
    assert cache.get(QUERY, USER, **CONFIG) is None
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    assert other.put(QUERY, USER, LIST, kind="query", **CONFIG)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == LIST
    assert cache.get(QUERY, USER, **CONFIG) is None
    assert other.stats()["invalidations"] == 1


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5])
def test_invalid_ttl_is_a_configuration_error(ttl):
    with pytest.raises(ValueError):
        CivicCache("invalid", ttl=ttl)
