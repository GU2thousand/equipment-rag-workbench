import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError
from rag_app.answering import context_defaults
from rag_app.core.models import (
    Answer,
    Block,
    Chunk,
    Claim,
    Document,
    Evidence,
    Hit,
    Locator,
    Options,
    Parsed,
    Plan,
    Principal,
    Query,
    Result,
    Retrieval,
)
from rag_app.indexing import retrieval_profile


def document(**changes):
    fields = {
        "document_id": "市级_1:v2.0", "document_family_id": "政策-1",
        "document_number": "示例〔2026〕1号", "document_version": "2",
        "source_hash": "ab" * 32, "title": "合成办理指南",
        "filename": "办理指南 2.pdf", "source_reference": "synthetic://civic/指南-2.pdf",
    }
    return Document(**(fields | changes))


def test_round_trip_preserves_source_location_and_multiple_claim_bindings():
    day = date(2026, 10, 1)
    doc = document(effective_from=day, effective_to=day, supersedes="市级_1:v1")
    loc = Locator(page_range=(1, 2), table_id="t1", row_id="r1", row=1, block_index=0)
    block = Block(block_id="b1", original_text="限时三日", locator=loc, cells=("三日",))
    parsed = Parsed(document=doc, blocks=(block,))
    assert Parsed.model_validate_json(parsed.model_dump_json()) == parsed
    assert parsed.model_dump(mode="json")["blocks"][0]["locator"]["page_number"] is None

    child = Chunk(
        chunk_id="c1", document=doc, block_id=block.block_id, text=block.original_text,
        parent_id="p1", locator=loc, char_range=(0, 4),
    )
    query = Query(question="限时多久？", as_of=day, history=("如何办理？",))
    plan = Plan(query=query, normalized="限时多久", variants=("办理期限", query.question))
    hit = Hit(chunk=child, score=0.4, lanes={"bm25": {"rank": 1, "score": 3.1}})
    evidence = Evidence(citation_id="e1", chunk=child, text=child.text, members=(child,))
    claim = Claim(
        claim_id="a1", citation_id="e1", document_id=doc.document_id,
        document_number=doc.document_number, document_version=doc.document_version,
        chunk_id=child.chunk_id, original_quote=child.text, text="三日",
        parent_id=child.parent_id, locator=loc, effective_date=day,
    )
    second = child.model_copy(update={"chunk_id": "c2", "block_id": "b2", "locator": Locator(page_number=3)})
    corroboration = Evidence(citation_id="e2", chunk=second, text=second.text)
    binding = claim.model_copy(update={"citation_id": "e2", "chunk_id": "c2", "locator": second.locator})
    result = Result(
        request_id="req-1", trace_id="trace-1", run_id="run-1", plan=plan,
        retrieval=Retrieval(candidates=(hit,), context=(evidence, corroboration)),
        answer=Answer(
            status="answered", answer="三日 [e1] [e2]", reason_code="OK",
            claims=(claim, binding), citations=("e1", "e2"), verified=True,
        ),
    )
    encoded = result.model_dump_json()
    claims = json.loads(encoded)["answer"]["claims"]
    assert claims[0]["effective_date"] == "2026-10-01"
    assert [(c["claim_id"], c["chunk_id"]) for c in claims] == [("a1", "c1"), ("a1", "c2")]
    assert Result.model_validate_json(encoded) == result


def test_optional_metadata_and_frozen_fields():
    doc = document(source_reference="", filename="")
    assert doc.synthetic and doc.effective_from is None and doc.effective_to is None
    assert Locator(paragraph_index=0, page_range=(1, 1)).page_number is None
    assert Principal().user_id == "anonymous" and Principal().roles == ()
    with pytest.raises(ValidationError):
        doc.status = "EXPIRED"
    first = Retrieval()
    first.trace["dense"] = []
    assert Retrieval().trace == {}


@pytest.mark.parametrize("bad_id", ["", ".", "..", "...", "a/b", "a\\b", "a b", "a\n", "a?"])
def test_invalid_source_identifiers(bad_id):
    with pytest.raises(ValidationError):
        document(document_id=bad_id)
    with pytest.raises(ValidationError):
        Query(question="申请", document_ids=(bad_id,))


@pytest.mark.parametrize("filename", ["..", ".", "../a", "/a", "a/b", "a\\b", "Z:a", "x\x00", "a\r\n"])
def test_unsafe_filenames(filename):
    with pytest.raises(ValidationError):
        document(filename=filename)


@pytest.mark.parametrize("reference", [
    "/docs/source", "file:///doc", "javascript:void(0)", "synthetic://../file",
    "https://user:pass@public.example/doc", "https://public.example/doc?key=value",
    "http://localhost/doc", "http://127.0.0.1/doc", "https://[::1]/doc",
    "https:///public.example/doc", "https://..public.example/doc",
])
def test_unsafe_source_references(reference):
    with pytest.raises(ValidationError):
        document(source_reference=reference)


def test_public_url_preserved_verbatim():
    reference = "https://public.example/示例.pdf"
    assert document(source_reference=reference, synthetic=False).source_reference == reference


@pytest.mark.parametrize("changes", [
    {"source_hash": "a" * 63}, {"source_hash": "A" * 64}, {"source_hash": "g" * 64},
    {"effective_from": "2026-10-02", "effective_to": "2026-10-01"},
    {"domain": "other"}, {"visibility": "all"}, {"status": "CURRENT"},
])
def test_invalid_document_metadata(changes):
    with pytest.raises(ValidationError):
        document(**changes)


@pytest.mark.parametrize("changes", [
    {"page_number": 0}, {"row": 0}, {"slide_number": 0}, {"paragraph_index": -1},
    {"block_index": -1}, {"page_range": (0, 1)}, {"page_range": (2, 1)},
])
def test_invalid_locations(changes):
    with pytest.raises(ValidationError):
        Locator(**changes)


@pytest.mark.parametrize("bounds", [(-1, 0), (3, 2)])
def test_invalid_character_offsets(bounds):
    with pytest.raises(ValidationError):
        Chunk(chunk_id="c", block_id="b", document=document(), text="文字", char_range=bounds)


def test_query_bounds_original_question_and_forbidden_controls():
    query = Query(question="问" * 2000, history=("问",) * 8, page_number=1, slide_number=1)
    for changes in (
        {"question": query.question + "？"}, {"history": query.history + ("问",)},
        {"page_number": 0}, {"slide_number": 0}, {"document_ids": ("d",) * 513},
        {"document_ids": ("d" * 257,)}, {"history": ("问" * 2001,)},
        {"compare_dates": ("2026-10-01",) * 33}, {"region": "区" * 257},
        {"roles": ["admin"]}, {"expected": True}, {"case_id": "example"},
    ):
        with pytest.raises(ValidationError):
            Query(**({"question": "问"} | changes))
    with pytest.raises(ValidationError):
        Plan(query=query, normalized="问", variants=("改写",))


def test_option_bounds():
    assert Options(threshold=0).threshold == 0
    assert Options(threshold=1).threshold == 1
    for field in ("top_k", "final_k", "max_chars", "dense_ms", "bm25_ms", "rerank_ms", "generation_ms"):
        assert getattr(Options(**{field: 1}), field) == 1
        with pytest.raises(ValidationError):
            Options(**{field: 0})
    for threshold in (-0.001, 1.001, float("nan")):
        with pytest.raises(ValidationError):
            Options(threshold=threshold)
    with pytest.raises(ValidationError):
        Options(access_filter=False)


@pytest.mark.parametrize("status", ["refused", "clarify", "system_error"])
def test_failure_cannot_return_facts(status):
    failure = {"status": status, "answer": "暂无结论", "reason_code": "UNCOVERED"}
    assert Answer(**failure).claims == ()
    with pytest.raises(ValidationError):
        Answer(**failure, citations=("c1",))
    with pytest.raises(ValidationError):
        Answer(**failure, calculations=({"result": 1},))


def test_original_equipment_profile_remains_available(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "config" / "equipment-final.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    for key, value in profile["environment"].items():
        monkeypatch.setenv(key, value)
    legacy = retrieval_profile()
    assert legacy == {
        "mode": "hybrid", "rerank": False, "rrf_k": profile["rrf_k"],
        "bm25_k1": profile["bm25"]["k1"], "bm25_b": profile["bm25"]["b"],
    }
    options = Options(mode=legacy["mode"], rerank=legacy["rerank"], **context_defaults())
    assert (options.top_k, options.final_k, options.max_chars) == (10, 5, 6000)
    assert Options().final_k == 6
