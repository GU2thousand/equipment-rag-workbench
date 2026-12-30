import hashlib
import logging
import math
import re
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from time import monotonic
from typing import Literal
from uuid import uuid4

import psycopg
from psycopg import Connection, IsolationLevel, sql
from psycopg.types.json import Jsonb

from .eligibility import can_publish, eligible, publish, visible
from .models import Block, Document, Parsed, Plan, Principal

_LOG = logging.getLogger(__name__)
_SQL = Path(__file__).with_name("sql")
_BLOCKS = """
    SELECT document_id, jsonb_path_query_array(parsed, '$.blocks[0 to 19]')
    FROM document_index WHERE document_id = ANY(%s) AND state <> 'REVIEW'
"""


class _TimedCursor(psycopg.Cursor):
    def execute(self, query, params=None, **kwargs):
        start = monotonic()
        try:
            return super().execute(query, params, **kwargs)
        finally:
            elapsed = (monotonic() - start) * 1000
            if elapsed >= 250:
                _LOG.warning("db_slow_query", extra={"duration_ms": round(elapsed, 2)})


@dataclass(frozen=True)
class Catalog:
    documents: tuple[Document, ...]
    _connection: Connection

    def blocks(self, ids: Collection[str]) -> dict[str, tuple[Block, ...]]:
        selected = [d.document_id for d in self.documents if d.document_id in ids]
        if not selected:
            return {}
        return {
            key: tuple(Block.model_validate(block) for block in blocks)
            for key, blocks in self._connection.execute(_BLOCKS, (selected,))
        }


def _state(doc: Document) -> str:
    if doc.status == "PENDING_REVIEW":
        return "REVIEW"
    return "READY" if doc.status == "ACTIVE" else "HISTORICAL"


def _checked(parsed: Parsed, data: bytes) -> Parsed:
    doc = parsed.document
    if hashlib.sha256(data).hexdigest() != doc.source_hash:
        raise ValueError("source hash mismatch")
    if parsed.needs_review and doc.status != "PENDING_REVIEW":
        return parsed.model_copy(update={"document": doc.model_copy(update={"status": "PENDING_REVIEW"})})
    return parsed


def _revision(conn: Connection) -> str:
    row = conn.execute(
        "SELECT namespace::text || '.' || generation::text FROM catalog_revision WHERE singleton"
    ).fetchone()
    if not row:
        raise RuntimeError("catalog revision is missing")
    return row[0]


def _empty(conn: Connection) -> bool:
    return conn.execute("SELECT NOT EXISTS (SELECT 1 FROM document_versions)").fetchone()[0]


def _registered(conn: Connection) -> dict[str, Document]:
    return {
        key: Document.model_validate(doc)
        for key, doc in conn.execute("SELECT document_id, document FROM catalog")
    }


def _insert(conn: Connection, items: Collection[tuple[Parsed, bytes]]) -> None:
    if not items:
        return
    docs = Jsonb([p.document.model_dump(mode="json") for p, _ in items])
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO originals VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [(p.document.source_hash, data) for p, data in items],
        )
        dimensions = ("regions", "service_items", "applicable_objects", "documents")
        for table in (*dimensions, "document_versions", "document_permissions"):
            insert = sql.SQL(
                "INSERT INTO {table} SELECT * FROM jsonb_populate_recordset(NULL::{table}, %s)"
            ).format(table=sql.Identifier(table))
            if table in dimensions:
                insert += sql.SQL(" ON CONFLICT DO NOTHING")
            cursor.execute(insert, (docs,))
        cursor.executemany(
            "INSERT INTO document_index (document_id, state, parsed) VALUES (%s, %s, %s)",
            [
                (
                    p.document.document_id,
                    _state(p.document),
                    Jsonb(p.model_dump(mode="json", exclude={"document"})),
                )
                for p, _ in items
            ],
        )


def _audit(conn: Connection, actor: Principal, request_id: str, action: str, details: dict) -> None:
    safe = {
        key: value
        for key, value in details.items()
        if key in {"elapsed_ms", "duration_ms", "count", "cache_hit", "status_code"}
        and isinstance(value, (int, float))
        and math.isfinite(value)
    }
    actions = {"publish", "search", "ask", "upload", "original", "graphql", "trace", "denied"}
    conn.execute(
        "INSERT INTO audit_log (actor_hash, request_hash, action, details) VALUES (%s, %s, %s, %s)",
        (
            hashlib.sha256(actor.user_id.encode()).hexdigest(),
            hashlib.sha256(request_id.encode()).hexdigest(),
            action if action in actions else "other",
            Jsonb(safe),
        ),
    )


class PostgresStore:
    def __init__(self, dsn: str, *, schema: str = "civic"):
        if not dsn.strip() or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("explicit database and valid schema required")
        if schema.startswith("pg_") or schema in {"public", "information_schema"}:
            raise ValueError("use a dedicated schema")
        self._dsn = dsn
        self.schema = schema

    @contextmanager
    def _transaction(self, mode: Literal["read", "serial", "append"] = "read") -> Iterator[Connection]:
        with psycopg.connect(
            self._dsn,
            connect_timeout=3,
            cursor_factory=_TimedCursor,
            options=f"-csearch_path={self.schema},pg_temp -cstatement_timeout=15000 -clock_timeout=5000",
        ) as conn:
            if mode == "serial":
                conn.isolation_level = IsolationLevel.READ_COMMITTED
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self.schema,))
            elif mode == "read":
                conn.isolation_level = IsolationLevel.REPEATABLE_READ
                conn.read_only = True
            yield conn

    def migrate(self) -> None:
        with self._transaction("serial") as conn:
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    name text PRIMARY KEY, checksum text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            applied = dict(conn.execute("SELECT name, checksum FROM schema_migrations"))
            migrations = sorted(_SQL.glob("*.sql"))
            if not migrations or applied.keys() - {path.name for path in migrations}:
                raise ValueError("missing migration files")
            for path in migrations:
                data = path.read_bytes()
                checksum = hashlib.sha256(data).hexdigest()
                if path.name in applied:
                    if applied[path.name] != checksum:
                        raise ValueError("applied migration changed")
                    continue
                conn.execute(data.decode())
                conn.execute(
                    "INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)", (path.name, checksum)
                )

    def is_empty(self) -> bool:
        with self._transaction() as conn:
            return _empty(conn)

    def seed(self, items: tuple[tuple[Parsed, bytes], ...], *, if_empty: bool = False) -> None:
        with self._transaction("serial") as conn:
            if if_empty and not _empty(conn):
                return
            known = {} if if_empty else _registered(conn)
            mutable = {"status", "supersedes", "effective_to"}
            pending = []
            for parsed, data in items:
                parsed = _checked(parsed, data)
                doc = parsed.document
                if doc.document_id in known:
                    prior = known[doc.document_id]
                    if prior.model_dump(exclude=mutable) != doc.model_dump(exclude=mutable):
                        raise ValueError("document ID already assigned")
                    continue
                known[doc.document_id] = doc
                pending.append((parsed, data))
            _insert(conn, pending)

    def revision(self) -> str:
        with self._transaction() as conn:
            return _revision(conn)

    def load(self) -> tuple[Parsed, ...]:
        return self.load_snapshot()[1]

    def load_snapshot(self) -> tuple[str, tuple[Parsed, ...]]:
        with self._transaction() as conn:
            revision = _revision(conn)
            return revision, tuple(
                Parsed(document=document, **parsed)
                for document, parsed in conn.execute("""
                    SELECT document, parsed FROM catalog JOIN document_index USING (document_id)
                    ORDER BY document_id
                """)
            )

    def save(self, parsed: Parsed, data: bytes, actor: Principal, *, review: bool | None = None) -> bool:
        parsed = _checked(parsed, data)
        incoming = parsed.document
        if not can_publish(incoming, actor):
            raise PermissionError("publication denied")
        with self._transaction("serial") as conn:
            old = _registered(conn)
            for doc in old.values():
                same_version = (
                    doc.domain == incoming.domain
                    and doc.document_family_id == incoming.document_family_id
                    and doc.document_number == incoming.document_number
                    and doc.document_version == incoming.document_version
                )
                if (
                    same_version or doc.document_id in (incoming.document_id, incoming.supersedes)
                ) and not can_publish(doc, actor):
                    raise PermissionError("publication denied")
            target = old.get(incoming.document_id)
            pending = target is not None and target.status == "PENDING_REVIEW"
            if review is True and (not pending or incoming.status != "ACTIVE"):
                raise ValueError("review target changed")
            if review is False and pending:
                incoming = incoming.model_copy(update={"status": "PENDING_REVIEW"})
            updated = publish(tuple(old.values()), incoming)
            changed = [d for d in updated if d != old.get(d.document_id)]
            if not changed:
                return False
            for doc in changed:
                if (
                    doc.document_id == incoming.document_id
                    and doc.supersedes
                    and not can_publish(old[doc.supersedes], actor)
                ):
                    raise PermissionError("publication denied")
                prior = old.get(doc.document_id)
                if prior is None:
                    _insert(conn, [(parsed.model_copy(update={"document": doc}), data)])
                    continue
                if not can_publish(prior, actor):
                    raise PermissionError("publication denied")
                conn.execute(
                    """
                    UPDATE document_versions SET status=%s, effective_to=%s, supersedes=%s
                    WHERE document_id=%s
                """,
                    (doc.status, doc.effective_to, doc.supersedes, doc.document_id),
                )
                approved = prior.status == "PENDING_REVIEW" and doc.status == "ACTIVE"
                payload = Jsonb(parsed.model_dump(mode="json", exclude={"document"})) if approved else None
                conn.execute(
                    """
                    UPDATE document_index SET state=%s, parsed=coalesce(%s, parsed), changed_at=now()
                    WHERE document_id=%s
                """,
                    (_state(doc), payload, doc.document_id),
                )
            _audit(conn, actor, uuid4().hex, "publish", {"count": len(changed)})
        return True

    def original(self, document_id: str, principal: Principal) -> bytes | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT document FROM catalog WHERE document_id=%s", (document_id,)
            ).fetchone()
            if not row:
                return None
            doc = Document.model_validate(row[0])
            if not visible(doc, principal) or (
                doc.status == "PENDING_REVIEW" and not can_publish(doc, principal)
            ):
                return None
            return conn.execute(
                "SELECT content FROM originals WHERE source_hash=%s", (doc.source_hash,)
            ).fetchone()[0]

    def index_status(self, document_id: str) -> str | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT state FROM document_index WHERE document_id=%s", (document_id,)
            ).fetchone()
            return row[0] if row else None

    @contextmanager
    def catalog(self, principal: Principal, plan: Plan, today: date) -> Iterator[Catalog]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT document FROM catalog WHERE domain=%s ORDER BY document_id", (plan.query.domain,)
            )
            documents = tuple(Document.model_validate(row[0]) for row in rows)
            yield Catalog(eligible(documents, principal, plan, today), conn)

    def audit(self, principal: Principal, request_id: str, action: str, details: dict) -> None:
        with self._transaction("append") as conn:
            _audit(conn, principal, request_id, action, details)

    def record_evaluation(self, run_id: str, config: dict, results: tuple[dict, ...]) -> None:
        rows = {row["case_id"]: (row["status"], row["metrics"]) for row in results}
        if not run_id or not rows or len(rows) != len(results):
            raise ValueError("expected unique case IDs in a named evaluation")
        with self._transaction("serial") as conn:
            existing = conn.execute(
                "SELECT config FROM evaluation_runs WHERE run_id=%s", (run_id,)
            ).fetchone()
            if existing:
                saved = {
                    key: (status, metrics)
                    for key, status, metrics in conn.execute(
                        "SELECT case_id, status, metrics FROM evaluation_results WHERE run_id=%s", (run_id,)
                    )
                }
                if existing[0] != config or saved != rows:
                    raise ValueError("evaluation run already exists")
                return
            conn.execute(
                "INSERT INTO evaluation_runs (run_id, config) VALUES (%s, %s)", (run_id, Jsonb(config))
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO evaluation_results VALUES (%s, %s, %s, %s)",
                    [(run_id, key, status, Jsonb(metrics)) for key, (status, metrics) in rows.items()],
                )
