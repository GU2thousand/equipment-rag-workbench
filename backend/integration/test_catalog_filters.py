import os
from datetime import date
from uuid import uuid4

import pytest

from rag_app.core.postgres import PostgresStore

from .test_postgres import RESTRICTED, STAFF, item, query


@pytest.fixture
def catalog():
    store = PostgresStore(os.environ["CIVIC_PG_DSN"], schema=f"civic_filter_{uuid4().hex}")
    store.migrate()

    def policy(key, applicant, region="云溪区", **changes):
        return item(key, service_item="绿化", applicable_object=applicant, region=region, **changes)

    store.seed(
        (
            policy("a-private", "家庭", **RESTRICTED),
            policy("away", "企业", "石桥区"),
            policy("business", "企业"),
            policy("city", "企业", "市级"),
            policy("general", "不限"),
            policy("old", "家庭", effective_to=date(2025, 12, 31)),
            policy("person", "个人"),
            item("other", region="杉浦县", applicable_object="社会组织"),
        )
    )
    return store


def test_omitted_filters_keep_each_applicant_and_region(catalog):
    data = query(
        catalog,
        """{
      area: documents(region:"云溪区") { id }
      service: policies(serviceItem:"绿化") { id }
      applicant: policies(applicableObject:"企业") { id }
      district: policies(region:"杉浦县", serviceItem:"绿化") { id }
    }""",
    )
    assert {key: [d["id"] for d in docs] for key, docs in data.items()} == {
        "area": ["business", "general", "person"],
        "service": ["away", "business", "city", "general", "person"],
        "applicant": ["away", "business", "city"],
        "district": ["city"],
    }


def test_specificity_and_visibility_apply_before_pagination_and_block_loading(catalog):
    source = """{
      page: documents(region:"云溪区", offset:1, first:1) { id blocks { blockId } }
      family: policies(region:"云溪区", applicableObject:"家庭") { id }
      direct: document(id:"a-private") { id }
      historical: policies(region:"云溪区", applicableObject:"家庭", asOf:"2025-12-31") { id }
    }"""
    assert query(catalog, source) == {
        "page": [{"id": "general", "blocks": [{"blockId": "block-general"}]}],
        "family": [{"id": "general"}],
        "direct": None,
        "historical": [{"id": "old"}],
    }
    entitled = query(catalog, source, STAFF)
    assert entitled["page"] == [{"id": "business", "blocks": [{"blockId": "block-business"}]}]
    assert entitled["family"] == [{"id": "a-private"}]
    assert entitled["direct"] == {"id": "a-private"}


def test_multiple_documents_for_one_scope_are_listed_together(catalog):
    catalog.seed((item("guide", service_item="绿化", applicable_object="个人"),))
    data = query(
        catalog,
        """{
      policies(serviceItem:"绿化", region:"云溪区", applicableObject:"个人") { id }
      document(id:"person") { id }
    }""",
    )
    assert data == {"policies": [{"id": "guide"}, {"id": "person"}], "document": {"id": "person"}}
