from datetime import date

import pytest

from rag_app.core.graphql_api import execute_query
from rag_app.core.models import Principal
from rag_app.core.postgres import PostgresStore


@pytest.mark.parametrize(
    "schema",
    [
        "public",
        "pg_catalog",
        "information_schema",
        "x,public",
        "a b",
        "abc; SELECT 1",
        "a" * 64,
    ],
)
def test_requires_an_isolated_schema(schema):
    with pytest.raises(ValueError):
        PostgresStore("unused", schema=schema)


@pytest.mark.parametrize(
    ("query", "variables"),
    [
        ("{ documents { roles owner departments } }", {}),
        ("{ documents { id blocks { originalText } } }", {}),
        ("{ __schema { types { name } } }", {}),
        ("mutation { save(id: 7) }", {}),
        ("query A { documents { id } } query B { policies { id } }", {}),
        ("{ documents { ...F } } fragment F on Document { id ...F }", {}),
        ('{ a:search(question:"a"){status} b:search(question:"b"){status} }', {}),
        ("{ documents(first:51) { id } }", {}),
        ("{ documents(offset:-1) { id } }", {}),
        ('{ documents(asOf:"2026-13-42") { id } }', {}),
        ("{ policies { " + " ".join(f"a{i}:title" for i in range(65)) + " } }", {}),
        ("{" + "x{" * 600, {}),
        (" " * 8193, {}),
        ("query($n:Int!){documents(first:$n){id}}", {"n": 0}),
        ("query($q:String!){search(question:$q){status}}", {"q": "字" * 2001}),
        ("query($q:String!){search(question:$q){status}}", {"q": {"nested": []}}),
    ],
)
def test_rejects_invalid_or_unbounded_queries_before_access(query, variables):
    class NeverCalled:
        def catalog(self, *args):
            pytest.fail("unexpected database request")

    response = execute_query(
        NeverCalled(),
        Principal(),
        query,
        variables,
        search=lambda _: pytest.fail("unexpected search"),
        today=date(2026, 10, 1),
    )
    assert response["data"] is None and response["errors"]


def test_resolver_failures_do_not_echo_user_or_backend_data():
    def fail(_):
        raise RuntimeError("private source text")

    response = execute_query(
        None,
        Principal(),
        '{search(question:"private request"){status}}',
        {},
        search=fail,
        today=date(2026, 10, 1),
    )
    assert response["errors"] and response["data"] is None
    assert "private" not in str(response)
