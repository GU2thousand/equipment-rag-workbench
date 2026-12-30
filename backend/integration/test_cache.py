import os
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from uuid import uuid4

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

CONFIG = {"version": "day-1-v1", "model": "local:prompt-1", "options": Options()}
QUERY = Query(question="受理期限？", region="云溪区")
USER = Principal(
    user_id="user-1", roles=("staff",), regions=("云溪区",), departments=("服务处",)
)
DOCUMENTS = {"document_ids": ["guide-v1"]}


def make_answer() -> dict:
    doc = Document(
        document_id="guide-v1",
        document_family_id="guide",
        document_number="试字01",
        document_version="v1",
        title="申请指南",
        source_hash="1" * 64,
        effective_from="2025-01-01",
        visibility="restricted",
        roles=("staff",),
        region="云溪区",
        departments=("服务处",),
    )
    chunk = Chunk(chunk_id="first", block_id="section", document=doc, text="六个工作日")
    claim = Claim(
        claim_id="deadline",
        citation_id="policy",
        document_id=doc.document_id,
        document_number=doc.document_number,
        document_version=doc.document_version,
        chunk_id=chunk.chunk_id,
        original_quote=chunk.text,
        text=chunk.text,
    )
    return Result(
        request_id="req",
        trace_id="trace",
        run_id="run",
        plan=Plan(query=QUERY, normalized=QUERY.question, variants=(QUERY.question,)),
        retrieval=Retrieval(
            context=(Evidence(citation_id="policy", chunk=chunk, text=chunk.text),)
        ),
        answer=Answer(
            status="answered",
            answer=chunk.text,
            reason_code="OK",
            claims=(claim,),
            citations=("policy",),
            verified=True,
        ),
    ).model_dump(mode="json")


def test_real_redis_snapshot_scope_and_cross_instance_invalidation():
    url = os.environ["CIVIC_REDIS_URL"]
    namespace = f"integration-{uuid4().hex}"
    writer = CivicCache(url, namespace=namespace, ttl=15)
    reader = CivicCache(url, namespace=namespace, ttl=15)
    separate = CivicCache(url, namespace=f"integration-{uuid4().hex}", ttl=15)
    assert reader.read(QUERY, USER, **CONFIG) == (None, False)
    assert writer.put(QUERY, USER, make_answer(), **CONFIG)
    assert writer.put(QUERY, USER, DOCUMENTS, kind="query", **CONFIG)
    assert separate.put(QUERY, USER, DOCUMENTS, kind="query", **CONFIG)
    assert reader.read(QUERY, USER, kind="query", **CONFIG) == (DOCUMENTS, False)
    payload, failed = reader.read(QUERY, USER, **CONFIG)
    assert not failed and payload is not None
    hit = restore_result(payload)
    assert hit.answer.verified and hit.answer.answer == "六个工作日"
    assert hit.cache_status == "hit" and hit.request_id != "req"
    for change in (
        {"user_id": "user-2"},
        {"roles": ()},
        {"regions": ()},
        {"departments": ()},
    ):
        other = USER.model_copy(update=change)
        assert reader.get(QUERY, other, **CONFIG) is None
        assert reader.get(QUERY, other, kind="query", **CONFIG) is None
    assert reader.get(QUERY, USER, **(CONFIG | {"version": "day-1-v2"})) is None
    assert reader.get(QUERY, USER, **(CONFIG | {"model": "local:prompt-2"})) is None
    assert writer.invalidate()
    assert reader.get(QUERY, USER, kind="query", **CONFIG) is None
    assert reader.get(QUERY, USER, **CONFIG) is None
    assert separate.get(QUERY, USER, kind="query", **CONFIG) == DOCUMENTS
    assert writer.stats()["invalidations"] == 1
    assert reader.stats()["errors"] == writer.stats()["errors"] == 0
    assert reader.stats()["hits"] == 2
    assert reader.stats()["misses"] == 13


def test_real_redis_ttl():
    cache = CivicCache(
        os.environ["CIVIC_REDIS_URL"], ttl=1, namespace=f"integration-{uuid4().hex}"
    )
    assert cache.put(QUERY, USER, DOCUMENTS, kind="query", **CONFIG)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) == DOCUMENTS
    sleep(1.1)
    assert cache.get(QUERY, USER, kind="query", **CONFIG) is None
    assert cache.stats()["errors"] == 0
    assert cache.stats()["hit_rate"] == 0.5


def test_real_redis_parallel_users():
    cache = CivicCache(
        os.environ["CIVIC_REDIS_URL"], ttl=15, namespace=f"integration-{uuid4().hex}"
    )
    users = [Principal(user_id=f"staff-{i}") for i in range(16)]

    def put(user):
        return cache.put(
            QUERY,
            user,
            {"document_ids": [f"guide-{user.user_id}"]},
            kind="query",
            **CONFIG,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(put, users))
        results = list(
            pool.map(lambda user: cache.get(QUERY, user, kind="query", **CONFIG), users)
        )
    assert results == [{"document_ids": [f"guide-staff-{i}"]} for i in range(16)]
    assert cache.stats()["errors"] == 0
    assert cache.stats()["hits"] == len(users)
