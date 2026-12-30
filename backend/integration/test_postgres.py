import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from rag_app.core import postgres
from rag_app.core.graphql_api import execute_query
from rag_app.core.models import (
    Answer,
    Block,
    Chunk,
    Claim,
    Document,
    Evidence,
    Hit,
    Locator,
    Parsed,
    Plan,
    Principal,
    Result,
    Retrieval,
)
from rag_app.core.postgres import _BLOCKS, Catalog, PostgresStore

TODAY = date(2026, 10, 1)
PUBLIC = Principal()
PUBLISHER = Principal(user_id="editor", roles=("publisher",), regions=("云溪区",))
STAFF = Principal(user_id="reader", roles=("staff",), regions=("云溪区",), departments=("事务科",))
RESTRICTED = {"visibility": "restricted", "roles": ("staff",), "departments": ("事务科",)}


@pytest.fixture()
def store():
    database = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=f"civic_test_{uuid4().hex}")
    database.migrate()
    return database


def item(key, **changes):
    data = f"演示材料 {key}".encode()
    doc = Document(
        **(
            {
                "document_id": key,
                "document_family_id": key,
                "document_number": f"演示〔2024〕{key}",
                "document_version": "1",
                "source_hash": hashlib.sha256(data).hexdigest(),
                "title": f"指南{key}",
                "service_item": f"事项{key}",
                "region": "云溪区",
                "effective_from": date(2024, 1, 1),
                "source_reference": f"synthetic://test/{key}",
            }
            | changes
        )
    )
    block = Block(block_id=f"block-{key}", original_text=data.decode(), locator=Locator(page_number=2))
    return Parsed(document=doc, blocks=(block,)), data


def query(store, source, actor=PUBLIC, *, search=None, variables=None):
    response = execute_query(store, actor, source, variables or {}, search=search, today=TODAY)
    assert "errors" not in response, response
    return response["data"]


def test_seeding_is_atomic_and_repeating_it_never_reactivates_old_versions(store):
    store.migrate()
    first = item("v1")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.seed((first, item("broken", supersedes="missing")))
    assert store.load() == ()
    with store._transaction() as conn:
        assert conn.execute("SELECT count(*) FROM originals").fetchone() == (0,)
    with pytest.raises(ValueError, match="hash"):
        store.seed(((first[0], b"incorrect"),))
    store.seed((first, first))
    assert store.load() == (first[0],)
    second = item(
        "v2",
        document_family_id="v1",
        document_number=first[0].document.document_number,
        document_version="2",
        service_item="事项v1",
        effective_from=date(2025, 1, 1),
    )
    assert store.save(*second, actor=PUBLISHER) is True
    assert store.save(*second, actor=PUBLISHER) is False
    store.seed((first,))
    store.migrate()
    old, new = store.load()
    assert (old.document.status, old.document.effective_to) == ("DEPRECATED", date(2024, 12, 31))
    assert new.document.supersedes == "v1"
    assert store.index_status("v1") == "HISTORICAL"
    assert store.index_status("v2") == "READY"
    assert store.original("v1", PUBLIC) == first[1]
    assert store.original("v2", PUBLIC) == second[1]
    assert query(
        store,
        """{
      old: document(id:"v1") { id }
      history: document(id:"v1",asOf:"2024-12-31") { id effectiveTo }
      now: policies(region:"云溪区",asOf:"2025-01-01") { id documentVersion }
    }""",
    ) == {
        "old": None,
        "history": {"id": "v1", "effectiveTo": "2024-12-31"},
        "now": [{"id": "v2", "documentVersion": "2"}],
    }


def test_equal_bytes_do_not_permit_changed_version_identity_or_acl_on_seed(store):
    store.seed((item("v1", **RESTRICTED),))
    for changed in (item("v1"), item("v1", **RESTRICTED, document_version="2")):
        with pytest.raises(ValueError):
            store.seed((changed,))
    assert store.original("v1", PUBLIC) is None
    assert store.original("v1", STAFF) == item("v1")[1]


def test_publish_requires_role_scope_and_access_to_predecessor(store):
    for actor in (
        PUBLIC,
        STAFF,
        PUBLISHER.model_copy(update={"regions": ("石桥区",)}),
        Principal(user_id="admin", roles=("admin",)),
    ):
        with pytest.raises(PermissionError):
            store.save(*item("x"), actor=actor)
    store.seed((item("private", **RESTRICTED),))
    with pytest.raises(PermissionError):
        store.save(*item("x", supersedes="private"), actor=PUBLISHER)
    assert [p.document.document_id for p in store.load()] == ["private"]


def test_unreviewed_parse_stays_private_until_authorized_approval(store):
    parsed, data = item("pending")
    store.save(parsed.model_copy(update={"needs_review": True}), data, PUBLISHER)
    assert store.index_status("pending") == "REVIEW"
    assert store.original("pending", PUBLIC) is None
    assert store.original("pending", PUBLISHER) == data
    assert query(store, "{documents { id }}") == {"documents": []}
    store.save(parsed, data, PUBLISHER)
    assert store.index_status("pending") == "READY"
    assert store.load() == (parsed,)
    assert query(store, "{documents { id }}") == {"documents": [{"id": "pending"}]}


def test_competing_writers_cannot_fork_a_published_chain(store):
    store.seed((item("original"),))

    def publish(key):
        candidate = item(
            key,
            document_family_id="original",
            service_item="事项original",
            effective_from=date(2025, 2, 1),
            supersedes="original",
        )
        try:
            store.save(*candidate, actor=PUBLISHER)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(publish, ("new1", "new2"))) == [False, True]
    records = store.load()
    assert len(records) == 2 and sum(p.document.status == "ACTIVE" for p in records) == 1


def test_access_precedes_pagination_direct_lookup_nested_blocks_and_originals(store):
    store.seed((item("a", **RESTRICTED), item("b"), item("c", domain="equipment")))
    source = """{
      documents(first:1) { id blocks { blockId pageNumber } }
      direct:document(id:"a") { title sourceReference }
      policies(offset:1) { id }
      equipment:documents(domain:"equipment") { id }
    }"""
    for actor in (
        PUBLIC,
        STAFF.model_copy(update={"user_id": "anonymous"}),
        STAFF.model_copy(update={"regions": ("石桥区",)}),
        STAFF.model_copy(update={"roles": ("publisher",)}),
        STAFF.model_copy(update={"departments": ("其他科",)}),
    ):
        assert query(store, source, actor) == {
            "documents": [{"id": "b", "blocks": [{"blockId": "block-b", "pageNumber": 2}]}],
            "direct": None,
            "policies": [],
            "equipment": [{"id": "c"}],
        }
        assert store.original("a", actor) is None
        assert store.original("missing", actor) is None
    entitled = query(store, source, STAFF)
    assert entitled["documents"] == [{"id": "a", "blocks": [{"blockId": "block-a", "pageNumber": 2}]}]
    assert entitled["direct"]["title"] == "指南a" and entitled["policies"] == [{"id": "b"}]
    assert store.original("a", STAFF) == item("a")[1]


def test_search_rechecks_source_identity_and_citations_across_users(store):
    records = (item("a", **RESTRICTED), item("b"), item("c", effective_to=date(2025, 1, 1)))
    store.seed(records)

    def search(request):
        chunks = [
            Chunk(
                chunk_id=f"chunk-{p.document.document_id}",
                document=p.document,
                block_id=p.blocks[0].block_id,
                text=data.decode(),
                locator=p.blocks[0].locator,
            )
            for p, data in records
        ]
        chunks.append(
            chunks[1].model_copy(
                update={
                    "chunk_id": "stale",
                    "document": chunks[1].document.model_copy(update={"source_hash": "0" * 64}),
                }
            )
        )
        stale = chunks.pop()
        chunks[:0] = [stale.model_copy(update={"chunk_id": f"stale-{i}"}) for i in range(20)]
        hits = tuple(Hit(chunk=c, score=1.0) for c in chunks)
        context = tuple(Evidence(citation_id=c.chunk_id, chunk=c, text=c.text) for c in chunks)
        claims = tuple(
            Claim(
                claim_id=c.chunk_id,
                citation_id=c.chunk_id,
                chunk_id=c.chunk_id,
                document_id=c.document.document_id,
                document_number=c.document.document_number,
                document_version="1",
                locator=c.locator,
                original_quote=c.text,
                text=c.text,
            )
            for c in chunks
        )
        return Result(
            request_id="r",
            trace_id="t",
            run_id="s",
            plan=Plan(query=request, normalized=request.question, variants=(request.question,)),
            retrieval=Retrieval(candidates=hits, context=context),
            answer=Answer(
                status="answered",
                answer="private answer",
                reason_code="OK",
                claims=claims,
                citations=tuple(c.citation_id for c in claims),
                verified=True,
            ),
        )

    source = """query Find($q:String!){search(question:$q) {
      hits { chunkId document { id title blocks { blockId } } }
      citations { quote pageNumber document { id } }
    }}"""
    for actor, keys in ((PUBLIC, ["b"]), (STAFF, ["a", "b"])):
        result = query(store, source, actor, search=search, variables={"q": "材料"})["search"]
        assert result["hits"] == [
            {
                "chunkId": f"chunk-{key}",
                "document": {"id": key, "title": f"指南{key}", "blocks": [{"blockId": f"block-{key}"}]},
            }
            for key in keys
        ]
        assert result["citations"] == [
            {"quote": f"演示材料 {key}", "pageNumber": 2, "document": {"id": key}} for key in keys
        ]


def test_evaluations_are_immutable_and_audit_discards_free_text(store):
    cases = ({"case_id": "e1", "status": "ok", "metrics": {"recall": 0.8}},)
    store.record_evaluation("run", {"model": "local"}, cases)
    store.record_evaluation("run", {"model": "local"}, cases)
    with pytest.raises(ValueError, match="already exists"):
        store.record_evaluation("run", {"model": "other"}, cases)
    store.audit(
        STAFF,
        "private-id",
        "search",
        {
            "count": 4,
            "duration_ms": 9.5,
            "question": "private",
            "token": "private",
            "status_code": "private",
        },
    )
    with store._transaction() as conn:
        assert conn.execute("SELECT metrics FROM evaluation_results").fetchall() == [({"recall": 0.8},)]
        audit = conn.execute("SELECT actor_hash, request_hash, details FROM audit_log").fetchone()
        assert audit[2] == {"count": 4, "duration_ms": 9.5}
        assert "private" not in str(audit) and STAFF.user_id not in str(audit)


def test_nested_sql_counts_and_query_plan(store, monkeypatch):
    keys = [f"d{i:02d}" for i in range(12)]
    store.seed(tuple(item(key) for key in keys))
    source = "{ documents(first:12) { id blocks { blockId pageNumber } } }"
    expected = [{"id": key, "blocks": [{"blockId": f"block-{key}", "pageNumber": 2}]} for key in keys]
    original_execute = psycopg.Cursor.execute
    batch = Catalog.blocks
    selected_rows = []

    def counted(self, *args, **kwargs):
        cursor = original_execute(self, *args, **kwargs)
        if cursor.statusmessage.startswith("SELECT "):
            selected_rows.append(cursor.rowcount)
        return cursor

    def naive(self, ids):
        return {key: batch(self, [key])[key] for key in ids}

    counts = {"naive": [], "batch": []}
    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Cursor, "execute", counted)
        for _ in range(5):
            for name, loader in (("naive", naive), ("batch", batch)):
                patch.setattr(Catalog, "blocks", loader)
                selected_rows.clear()
                assert query(store, source)["documents"] == expected
                counts[name].append(len(selected_rows))
                assert sum(selected_rows) == 2 * len(keys)
    assert counts == {"naive": [13] * 5, "batch": [2] * 5}
    with store._transaction() as conn:
        plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + _BLOCKS, (keys,)).fetchone()[0][0][
            "Plan"
        ]
    assert plan["Actual Rows"] == len(keys)
    print(json.dumps({"selects": counts, "plan": plan["Node Type"], "rows": plan["Actual Rows"]}))


def test_slow_query_signal_contains_duration_without_sql_or_parameters(store, caplog):
    with store._transaction() as conn:
        conn.execute("SELECT pg_sleep(0.27), %s::text", ("private text",))
    event = next(record for record in caplog.records if record.getMessage() == "db_slow_query")
    assert event.duration_ms >= 250
    assert "private text" not in caplog.text and "pg_sleep" not in caplog.text


def test_upgrade_keeps_existing_versions_and_initializes_revision_once(tmp_path, monkeypatch):
    old = postgres._SQL / "001_catalog.sql"
    (tmp_path / old.name).write_bytes(old.read_bytes())
    database = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=f"civic_test_{uuid4().hex}")
    with monkeypatch.context() as patch:
        patch.setattr(postgres, "_SQL", tmp_path)
        database.migrate()
        database.seed((item("existing"),))
    database.migrate()
    revision = database.revision()
    database.migrate()
    assert database.load_snapshot() == (revision, (item("existing")[0],))


def test_initial_load_is_atomic_across_workers(store):
    assert store.is_empty()
    initial = store.revision()

    def boot(key):
        other = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
        other.seed((item(key),), if_empty=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(boot, ("first", "second")))
    loaded = store.load()
    assert len(loaded) == 1 and loaded[0].document.document_id in {"first", "second"}
    assert not store.is_empty() and initial != store.revision()


def test_revision_tracks_committed_metadata_permissions_and_parsed_data_only(store):
    other = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
    first = item("guide")
    store.seed((first,))
    revision, original = other.load_snapshot()
    assert original == (first[0],)
    store.migrate()
    store.seed((first,))
    store.save(*first, actor=PUBLISHER)
    store.audit(PUBLIC, "r1", "search", {"count": 1})
    store.record_evaluation("test", {}, ({"case_id": "e1", "status": "pass", "metrics": {"mrr5": None}},))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.seed((item("broken", supersedes="missing"),))
    assert other.revision() == revision

    with store._transaction("serial") as conn:
        conn.execute("UPDATE document_permissions SET visibility='restricted' WHERE document_id='guide'")
        assert other.load_snapshot() == (revision, original)
    restricted = other.revision()
    assert restricted != revision and other.original("guide", PUBLIC) is None

    with store._transaction("serial") as conn:
        conn.execute("""UPDATE document_index SET parsed=jsonb_set(parsed, '{provider}', '"updated"')
                        WHERE document_id='guide'""")
    current, rows = other.load_snapshot()
    assert current != restricted and rows[0].provider == "updated"
    with store._transaction("serial") as conn:
        conn.execute("UPDATE document_versions SET title='新标题' WHERE document_id='guide'")
    assert other.revision() != current and other.load()[0].document.title == "新标题"


def test_snapshot_cannot_pair_one_revision_with_another_commits_rows(store, monkeypatch):
    peer = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
    store.seed((item("first"),))
    before = store.revision()
    execute = psycopg.Cursor.execute
    committed = False

    def commit_between_reads(self, *args, **kwargs):
        nonlocal committed
        cursor = execute(self, *args, **kwargs)
        if not committed and cursor.statusmessage.startswith("SELECT "):
            committed = True
            peer.save(*item("second"), actor=PUBLISHER)
        return cursor

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Cursor, "execute", commit_between_reads)
        snapshot = store.load_snapshot()
    assert committed and snapshot == (before, (item("first")[0],))
    assert store.revision() != before and len(store.load()) == 2


def test_concurrent_same_version_uploads_report_exactly_one_commit(store):
    keys = ("one", "one", "alias", "alias")
    start = Barrier(len(keys), timeout=10)

    def upload(key):
        peer = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
        start.wait()
        return peer.save(*item("shared", document_id=key), actor=PUBLISHER, review=False)

    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        results = list(pool.map(upload, keys))
    assert results.count(True) == 1 and results.count(False) == 3
    revision, rows = store.load_snapshot()
    assert len(rows) == 1 and rows[0].document.document_id == keys[results.index(True)]
    for key in set(keys):
        assert store.save(*item("shared", document_id=key), actor=PUBLISHER, review=False) is False
    assert store.revision() == revision
    with store._transaction() as conn:
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='publish'").fetchone() == (1,)


@pytest.mark.parametrize("collision", ["id", "version"])
def test_conflicting_concurrent_upload_is_not_a_duplicate(store, collision):
    start = Barrier(2, timeout=10)

    def upload(key):
        peer = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
        changes = (
            {"document_id": "shared"}
            if collision == "id"
            else {"document_family_id": "shared", "document_number": "N", "service_item": "共享事项"}
        )
        start.wait()
        try:
            return peer.save(*item(key, **changes), actor=PUBLISHER, review=False)
        except ValueError as exc:
            assert "private-id-" not in str(exc)
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload, ("private-id-a", "private-id-b")))
    assert results.count(True) == 1 and results.count("conflict") == 1
    assert len(store.load()) == 1


def test_duplicate_checks_do_not_reveal_restricted_identity_or_widen_access(store):
    store.seed((item("policy", document_id="private-record", **RESTRICTED), item("other")))
    before = store.revision()
    for candidate in (
        item("policy", document_id="alias"),
        item("policy", document_id="other"),
        item("other", document_id="private-record"),
    ):
        with pytest.raises(PermissionError, match="^publication denied$"):
            store.save(*candidate, actor=PUBLISHER, review=False)
    authorized = PUBLISHER.model_copy(update={"roles": ("publisher", "staff"), "departments": ("事务科",)})
    assert store.save(*item("policy", document_id="another", **RESTRICTED), actor=authorized) is False
    for scope in ({}, RESTRICTED | {"roles": ("staff", "publisher")}, RESTRICTED | {"departments": ()}):
        with pytest.raises(ValueError) as rejected:
            store.save(
                *item("policy", document_id="new", document_version="2", effective_from=TODAY, **scope),
                actor=authorized,
                review=False,
            )
        assert "private-record" not in str(rejected.value)
    assert store.revision() == before
    assert store.original("private-record", PUBLIC) is None


def test_only_a_current_review_can_activate_pending_data(store):
    peer = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=store.schema)
    parsed, data = item("draft")
    with pytest.raises(ValueError):
        peer.save(parsed, data, PUBLISHER, review=True)
    assert store.save(parsed.model_copy(update={"needs_review": True}), data, PUBLISHER, review=False)
    pending = store.revision()
    assert peer.save(parsed, data, PUBLISHER, review=False) is False
    assert peer.save(*item("draft", document_id="alias"), actor=PUBLISHER, review=False) is False
    assert store.revision() == pending and store.index_status("draft") == "REVIEW"
    assert store.save(parsed, data, PUBLISHER, review=True) is True
    with pytest.raises(ValueError):
        peer.save(parsed, data, PUBLISHER, review=True)
    assert peer.save(parsed, data, PUBLISHER, review=False) is False
    assert store.load() == (parsed,)
