import json
import subprocess
import sys

import pytest
from pydantic import ValidationError

from evaluation.evidence import (
    ChunkRef,
    EvidenceTarget,
    Group,
    IndexedChunk,
    Locator,
    Request,
    align,
    map_evidence,
)

HASH = "a" * 64
TEXT = "补办时限 １５ 日"
DOCUMENT = {"document_id": "permit-v2", "document_version": "v2", "source_hash": HASH}


def target(**changes):
    return EvidenceTarget(**{**DOCUMENT, "evidence_id": "e1", "evidence_text_or_fact": TEXT, **changes})


def chunk(**changes):
    return IndexedChunk(**{**DOCUMENT, "chunk_id": "c1", "block_id": "b1", "text": "补办时限15日", **changes})


def test_number_and_family_match_with_width_and_space_normalization():
    expected = target(document_id=None, document_number="S-40", document_family_id="permits")
    right = chunk(document_number="S-40", document_family_id="permits")
    wrong = chunk(document_number="S-40", document_family_id="receipts", chunk_id="c2")
    result = map_evidence(expected, (wrong, right))
    assert result.status == "mapped"
    assert result.confirmed == (ChunkRef(**DOCUMENT, block_id="b1", chunk_id="c1"),)
    assert not map_evidence(target(document_number="S-4"), (right,)).confirmed


@pytest.mark.parametrize(("changed", "reason"), [
    ({"source_hash": "b" * 64}, "source_hash_mismatch"),
    ({"document_version": "v1"}, "document_version_mismatch"),
    ({"document_id": "permit-v1"}, "family_member_changed"),
])
def test_reused_keys_cannot_rescue_an_old_version(changed, reason):
    g = target(document_family_id="permit", block_id="b1", chunk_id="c1")
    result = map_evidence(g, (chunk(document_family_id="permit", **changed),))
    assert result.status == "version_changed" and reason in result.reasons
    assert not result.confirmed


def test_origin_is_opt_in_and_cannot_override_a_file_hash():
    c = chunk(source_hash="b" * 64, origin_hash=HASH)
    assert map_evidence(target(), (c,)).status == "version_changed"
    linked = map_evidence(target(hash_scope="origin"), (c,))
    assert linked.status == "mapped" and linked.confirmed[0].source_hash == "b" * 64
    assert map_evidence(target(hash_scope="origin"), (chunk(),)).status == "review"


@pytest.mark.parametrize("changes", [
    {"document_id": "other"}, {"block_id": "b10"}, {"chunk_id": "c10"},
    {"text": "补办需要十五天"}, {"text": "补办时限150日"}, {"text": "补办时限1.5日"},
])
def test_a_filename_partial_key_or_similar_fact_never_confirms(changes):
    g = target(block_id="b1", chunk_id="c1")
    result = map_evidence(g, (chunk(**changes),))
    assert result.status == "unmapped" and result.reasons and not result.confirmed


@pytest.mark.parametrize(("wanted", "other"), [
    ({"page_number": 2}, {"page_number": 3}),
    ({"slide": 4, "shape_id": 1}, {"slide": 4, "shape_id": 2}),
    ({"paragraph_index": 0}, {"paragraph_index": 1}),
    ({"table_index": 1}, {"table_index": 2}),
    ({"line_start": 8, "line_end": 9}, {"line_start": 10}),
    ({"sheet": "甲", "row": 3}, {"sheet": "乙", "row": 3}),
    ({"sheet": "甲", "row": 3}, {"sheet": "甲", "row": 4}),
    ({"sheet": "甲", "cell_range": "B3:D3"}, {"sheet": "甲", "cell_range": "A3:C3"}),
])
def test_locator_is_required_even_for_a_unique_text(wanted, other):
    g = target(locator=Locator(**wanted))
    assert map_evidence(g, (chunk(locator=Locator(**wanted)),)).status == "mapped"
    assert map_evidence(g, (chunk(locator=Locator(**other)),)).status == "unmapped"
    assert map_evidence(g, (chunk(),)).status == "review"


def test_page_interval_distinguishes_coverage_from_overlap():
    g = target(locator=Locator(page_range=(3, 5)))
    assert map_evidence(g, (chunk(locator=Locator(page_number=5)),)).status == "mapped"
    assert map_evidence(g, (chunk(locator=Locator(page_range=(4, 6))),)).status == "review"
    assert map_evidence(g, (chunk(locator=Locator(page_range=(6, 7))),)).status == "unmapped"


def test_only_windows_covering_the_exact_block_interval_can_confirm():
    g = target(block_id="b1", char_range=(2, 9))
    a = chunk(text="甲：补办时限15日", char_range=(0, 9))
    b = chunk(chunk_id="c2", text="补办时限15日。", char_range=(2, 10))
    result = map_evidence(g, (a, b))
    assert result.status == "mapped"
    assert [c.chunk_id for c in result.confirmed] == ["c1", "c2"]
    partial = chunk(text="补办时限15", char_range=(2, 8))
    assert map_evidence(g, (partial,)).status == "review"
    assert map_evidence(g, (chunk(char_range=(15, 22)),)).status == "unmapped"
    assert map_evidence(g, (chunk(text="错补办时限15日", char_range=(2, 10)),)).status == "unmapped"


def test_ambiguity_and_unverified_transcripts_keep_unknown_bounds():
    a, b = chunk(), chunk(chunk_id="c2", block_id="b2")
    result = map_evidence(target(), (a, b))
    assert result.status == "ambiguous" and len(result.possible) == 2 and not result.confirmed
    uncertain = chunk(chunk_id="scan", unverified=True)
    req = Request(chunks=(a, uncertain), evidence=(target(),), groups=(Group(id="g", any_of=("e1",)),))
    report = align(req)
    group, = report.groups
    assert group.hit_bounds((uncertain.ref(),), 1) == (0, 1)
    assert group.hit_bounds((a.ref(),), 1) == (1, 1)
    assert not group.complete
    assert map_evidence(target(), (uncertain,)).status == "review"


@pytest.mark.parametrize("missing", [{"source_hash": None}, {"document_version": None}])
def test_missing_provenance_stays_unknown(missing):
    result = map_evidence(target(**missing), (chunk(),))
    assert result.status == "review" and result.possible and not result.confirmed


def test_table_row_boundaries_headers_and_numeric_tokens_are_preserved():
    g = target(evidence_text_or_fact="事项 | 时限\n补办 | 15日")
    right = chunk(text="|事项|时限|\n|---|---|\n|补办|１５日|")
    assert map_evidence(g, (right,)).status == "mapped"
    wrong = chunk(text="|事项|时限|\n|---|---|\n|换证|15日|\n|补办|30日|")
    assert map_evidence(g, (wrong,)).status == "unmapped"
    for body in ("13000元", "-3000元", "0000元", "3000元3000元"):
        assert not map_evidence(target(evidence_text_or_fact="3000元"), (chunk(text=body),)).confirmed


def test_any_of_unions_references_and_never_scores_unknown_as_miss():
    first = chunk()
    second = chunk(chunk_id="c2", text="换证时限8日")
    other = target(evidence_id="e2", evidence_text_or_fact="换证时限8日")
    missing = target(evidence_id="e3", document_id="unknown")
    also_first = target(evidence_id="e4")
    request = Request(chunks=(first, second), evidence=(target(), other, missing, also_first),
                      groups=(Group(id="g1", any_of=("e1", "e2", "e4")), Group(id="g2", any_of=("e2", "e3"))))
    known, partial = align(request).groups
    assert len(known.confirmed) == 2 and known.complete
    stale = chunk(source_hash="b" * 64).ref()
    assert known.hit_bounds((stale,), 1) == (0, 0)
    assert known.hit_bounds((stale, second.ref()), 2) == (1, 1)
    assert partial.hit_bounds((first.ref(), second.ref()), 1) == (0, 1)
    assert partial.hit_bounds((first.ref(), second.ref()), 2) == (1, 1)
    with pytest.raises(ValueError):
        partial.hit_bounds((), 0)


@pytest.mark.parametrize("bad_locator", [
    {"page_number": 0}, {"row": True}, {"page_range": (2, 1)},
    {"cell_range": "A:B", "sheet": "A"}, {"cell_range": "C2:A1", "sheet": "A"},
    {"cell_range": "A3", "sheet": "A", "row": 2}, {"unknown_position": 3},
])
def test_invalid_locations_cannot_silently_disappear(bad_locator):
    with pytest.raises(ValidationError):
        Locator(**bad_locator)


def test_reject_duplicate_or_dangling_keys():
    with pytest.raises(ValidationError):
        Request(chunks=(chunk(), chunk(block_id="other")), evidence=(target(),))
    with pytest.raises(ValidationError):
        Request(chunks=(), evidence=(target(), target()))
    with pytest.raises(ValidationError):
        Request(chunks=(), evidence=(target(),), groups=(Group(id="g", any_of=("absent",)),))


def test_standalone_cli_writes_a_new_report_without_source_text(tmp_path):
    input_path = tmp_path / "request.json"
    output_path = tmp_path / "result.json"
    request = Request(chunks=(chunk(),), evidence=(target(),), groups=(Group(id="g", any_of=("e1",)),))
    input_path.write_text(request.model_dump_json(), encoding="utf-8")
    command = [sys.executable, "-m", "evaluation.evidence", str(input_path), "--output", str(output_path)]
    subprocess.run(command, check=True)
    data = output_path.read_bytes()
    assert json.loads(data)["groups"][0]["confirmed"][0]["chunk_id"] == "c1"
    assert "补办" not in data.decode()
    assert subprocess.run(command, capture_output=True, check=False).returncode != 0
    assert output_path.read_bytes() == data
    input_path.write_text('{"chunks": ["private-fixture"]}', encoding="utf-8")
    failure = subprocess.run(command, capture_output=True, check=False)
    assert failure.returncode != 0 and b"private-fixture" not in failure.stderr


def test_truncated_rankings_need_an_explicit_end_of_list():
    request = Request(chunks=(chunk(),), evidence=(target(),), groups=(Group(id="g", any_of=("e1",)),))
    group, = align(request).groups
    assert group.hit_bounds((), 5) == (0, 1)
    assert group.hit_bounds((), 5, exhausted=True) == (0, 0)


def test_an_interval_inside_a_larger_amount_cannot_hide_a_digit():
    g = target(evidence_text_or_fact="3000元", block_id="b1", char_range=(1, 6))
    bad = chunk(text="13000元", char_range=(0, 6))
    assert not map_evidence(g, (bad,)).confirmed
    spaced = chunk(text="补办时限1 5日")
    assert not map_evidence(target(), (spaced,)).confirmed


@pytest.mark.parametrize("offsets", [False, True])
@pytest.mark.parametrize(("quote", "text", "expected"), [
    ("X200", "X200-Pro", "unmapped"),
    ("X200", "型号X200－Pro", "unmapped"),
    ("X200", "型号X200‑B", "unmapped"),
    ("X200", "型号X200+", "unmapped"),
    ("X200", "型号X200.Pro", "unmapped"),
    ("X200", "型号X200/Pro", "unmapped"),
    ("X200", "型号X200A", "unmapped"),
    ("X200-Pro", "型号X200-Pro-Max", "unmapped"),
    ("X200", "型号X200。", "mapped"),
    ("X200", "型号X200.", "mapped"),
    ("X200", "型号X200（标准版）", "mapped"),
    ("X200", "型号X200可用", "mapped"),
    ("X200", "型号X200，X201", "mapped"),
    ("X200", "|A100|X200|B300|", "mapped"),
    ("X200", "型号X200 3000", "mapped"),
    ("X200-Pro", "型号X200-Pro，已登记", "mapped"),
    ("3000", "金额3000.50", "unmapped"),
    ("234元", "金额1,234元", "unmapped"),
    ("1,234", "金额1,234,567元", "unmapped"),
    ("2024", "年份2024，2025", "mapped"),
    ("3000", "比例3000％", "unmapped"),
    ("3000", "比例3000‰", "unmapped"),
    ("3000", "金额3000 元", "unmapped"),
    ("3000", "功率3000千瓦", "unmapped"),
    ("3000", "温度3000℃", "unmapped"),
    ("3000", "重量3000kg", "unmapped"),
    ("3000元", "补贴3000元/年", "unmapped"),
    ("3000元", "1 3000元。", "mapped"),
    ("3000", "金额3000，已到账", "mapped"),
    ("3000%", "比例3000%。", "mapped"),
    ("3000元/年", "补贴3000元/年。", "mapped"),
])
def test_token_boundaries_with_and_without_offsets(quote, text, expected, offsets):
    start = 10 + text.index(quote)
    gold = target(evidence_text_or_fact=quote, block_id="b1",
                  char_range=(start, start + len(quote)) if offsets else None)
    candidate = chunk(text=text, char_range=(10, 10 + len(text)) if offsets else None)
    result = map_evidence(gold, (candidate,))
    assert result.status == expected
    if expected == "unmapped":
        assert result.reasons == ("partial_token",) and not result.confirmed
    else:
        assert result.confirmed == (candidate.ref(),)


def test_only_complete_occurrences_count_towards_ambiguity():
    gold = target(evidence_text_or_fact="X200")
    candidate = chunk(text="X200-Pro、X200")
    result = map_evidence(gold, (candidate, chunk(chunk_id="c2", text="X200-Pro")))
    assert result.status == "mapped" and result.confirmed == (candidate.ref(),)
    assert map_evidence(gold, (chunk(text="X200、X200"),)).status == "review"
    first = target(evidence_text_or_fact="X200", block_id="b1", char_range=(0, 4))
    positioned = chunk(text=candidate.text, char_range=(0, len(candidate.text)))
    assert map_evidence(first, (positioned,)).status == "unmapped"


def test_partial_window_cannot_erase_a_complete_interval():
    g = target(block_id="b1", char_range=(2, 9))
    complete = chunk(text="甲：补办时限15日", char_range=(0, 9))
    fragment = chunk(chunk_id="c2", text="补办时限15", char_range=(2, 8))
    request = Request(chunks=(complete, fragment), evidence=(g,), groups=(Group(id="g", any_of=("e1",)),))
    group, = align(request).groups
    assert group.hit_bounds((fragment.ref(),), 1) == (0, 1)
    assert group.hit_bounds((fragment.ref(), complete.ref()), 2) == (1, 1)
