import csv
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zipfile import ZipFile

import pdfplumber
import pytest
from bs4 import BeautifulSoup
from docx import Document as Word
from openpyxl import load_workbook
from pptx import Presentation
from rag_app.core.corpus import build_corpus, demo_calendar

from evaluation.civic_cases import FROZEN_HASHES, build_cases, freeze_hashes


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    directory = tmp_path_factory.mktemp("civic")
    return directory, build_corpus(directory)


def test_inventory(library, tmp_path):
    directory, documents = library
    assert len(documents) == len({d.document_id for d in documents}) == 420
    assert (
        len({d.source_hash for d in documents})
        == len({d.filename for d in documents})
        == 420
    )
    families = Counter(d.document_family_id for d in documents)
    assert len(families) == 210 and set(families.values()) == {2}
    assert len({d.service_item for d in documents}) == 70
    assert Counter(Path(d.filename).suffix for d in documents) == {
        ".pptx": 110,
        ".pdf": 70,
        ".xlsx": 70,
        ".csv": 70,
        ".docx": 35,
        ".html": 65,
    }
    manifest = (directory / "manifest.json").read_bytes()
    assert json.loads(manifest) == [d.model_dump(mode="json") for d in documents]
    assert build_corpus(tmp_path) == documents
    assert (tmp_path / "manifest.json").read_bytes() == manifest
    by_id = {d.document_id: d for d in documents}
    for d in documents:
        assert d.synthetic and d.source_reference.startswith("synthetic://")
        assert (
            d.publisher
            and d.document_number
            and d.license
            and d.region
            and d.applicable_object
        )
        assert d.published_on <= d.effective_from <= d.acquired_on
        assert (
            hashlib.sha256((directory / d.filename).read_bytes()).hexdigest()
            == d.source_hash
        )
        if d.supersedes:
            before = by_id[d.supersedes]
            assert before.document_family_id == d.document_family_id
            assert before.effective_to < d.effective_from


def test_calendar():
    calendar = demo_calendar()
    assert len(calendar) == 365
    assert not calendar[date(2026, 9, 7)] and calendar[date(2026, 9, 12)]
    assert not calendar[date(2026, 10, 1)] and calendar[date(2026, 10, 4)]
    assert date(2027, 1, 1) not in calendar


def _table_pages(path):
    extension = path.suffix
    if extension in (".docx", ".xlsx", ".pptx"):
        with ZipFile(path) as archive:
            assert {part.date_time for part in archive.infolist()} == {
                (2026, 10, 1, 0, 0, 0)
            }
    if extension == ".pdf":
        with pdfplumber.open(path) as pdf:
            assert len(pdf.pages) == 2
            first, second = pdf.pages
            (rows,) = first.extract_tables()
            (continuation,) = second.extract_tables()
            assert "（续表）" in second.extract_text()
            assert rows[0][2] == "办理时限（工作日）"
            assert continuation[0][2] == "办理时限"
            assert len(rows) == len(continuation) == 3
            return rows + continuation[1:], [
                first.extract_text(),
                second.extract_text(),
            ]
    if extension == ".xlsx":
        sheet = load_workbook(path)["受理清单"]
        rows = list(sheet.values)
        return rows[:5], [" ".join(cell or "" for cell in row) for row in rows]
    if extension == ".csv":
        with path.open(encoding="utf8") as stream:
            rows = list(csv.reader(stream))
        return rows[:5], [" ".join(row) for row in rows]
    if extension == ".html":
        html = BeautifulSoup(path.read_text(encoding="utf8"), "html.parser")
        (table,) = html.find_all("table")
        rows = [
            [c.text for c in row.find_all(["th", "td"])] for row in table.find_all("tr")
        ]
        return rows, [html.get_text("\n")]
    if extension == ".docx":
        doc = Word(path)
        (table,) = doc.tables
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        return rows, [
            "\n".join(p.text for p in doc.paragraphs)
            + "\n"
            + "\n".join(" ".join(row) for row in rows)
        ]
    deck = Presentation(path)
    assert len(deck.slides) == 2
    (table,) = [shape.table for shape in deck.slides[1].shapes if shape.has_table]
    rows = [[cell.text for cell in row.cells] for row in table.rows]
    slides = [
        "\n".join(s.text for s in slide.shapes if s.has_text_frame)
        for slide in deck.slides
    ]
    slides[1] += "\n" + "\n".join(" ".join(row) for row in rows)
    return rows, slides


@pytest.fixture(scope="module")
def physical(library):
    directory, documents = library
    return {d.document_id: _table_pages(directory / d.filename) for d in documents}


def test_distinct_physical_tables(library, physical):
    conditions, materials, exclusions = set(), set(), set()
    for d in library[1]:
        rows, leaves = physical[d.document_id]
        assert tuple(rows[0]) == ("项目", "受理条件", "办理时限（工作日）", "申请材料")
        assert [row[0] for row in rows[1:]] == [
            "首次申请",
            "信息变更",
            "补交材料",
            "撤回申请",
        ]
        conditions.add(rows[1][1])
        materials.add(rows[1][3])
        text = "\n".join(leaves)
        assert "岚川市虚构政策" in text and d.document_number in text
        assert f"受理后{rows[1][2]}个工作日办结" in text
        assert "注：" in text and "不予受理。" in text
        exclusions.add(text.split("注：")[1].split("不予受理。")[0])
    assert len(conditions) == len(materials) == len(exclusions) == 420


@pytest.fixture(scope="module")
def cases(library):
    return build_cases(library[1])


def test_split_and_fingerprints(cases, library):
    assert freeze_hashes(library[1], cases) == FROZEN_HASHES
    assert (
        len(cases)
        == len({c["question"] for c in cases})
        == len({c["case_id"] for c in cases})
        == 240
    )
    dev = [c for c in cases if c["split"] == "dev"]
    test = [c for c in cases if c["split"] == "test"]
    assert Counter(c["expected_behavior"] for c in dev) == {
        "answered": 64,
        "refused": 10,
        "clarify": 6,
    }
    assert Counter(c["expected_behavior"] for c in test) == {
        "answered": 112,
        "refused": 36,
        "clarify": 12,
    }
    assert Counter(
        c["reason_code"] for c in test if c["expected_behavior"] == "refused"
    ) == {
        "CONFLICT": 8,
        "REPEALED": 8,
        "UNCOVERED": 20,
    }
    for partition in (dev, test):
        tags = {tag for c in partition for tag in c["tags"]}
        assert {
            "condition",
            "single",
            "table",
            "cross_page",
            "unit",
            "footnote",
            "multi_document",
            "colloquial",
            "source_number",
            "source_page",
            "regional_conflict",
            "object_mismatch",
            "version",
            "history",
            "working_day",
            "subsidy",
            "uncovered",
            "clarification",
        } <= tags
    for key in ("service_item", "policy_family"):
        assert {c[key] for c in dev}.isdisjoint(c[key] for c in test)
    assert {
        tuple(c["gold_answer_points"]) for c in dev if c["gold_answer_points"]
    }.isdisjoint(tuple(c["gold_answer_points"]) for c in test)
    sources = {"dev": set(), "test": set()}
    for case in cases:
        allowed = set(case["allowed_sources"])
        forbidden = set(case["forbidden_sources"])
        assert not allowed & forbidden
        assert allowed | forbidden == {
            d.document_id for d in library[1] if d.service_item == case["policy_family"]
        }
        sources[case["split"]].update(allowed | forbidden)
        assert case["annotation_status"] == "generated_unreviewed"
        assert (
            case["generation_method"]
            and case["scoring_method"]
            and case["critical_errors"]
        )
        answerable = case["expected_behavior"] == "answered"
        assert (
            answerable
            == bool(allowed)
            == bool(case["gold_answer_points"])
            == bool(case["required_evidence_groups"])
        )
        assert len(set(case["gold_answer_points"])) == len(case["gold_answer_points"])
    assert not sources["dev"] & sources["test"]
    assert len(sources["dev"] | sources["test"]) == 420


def test_evidence_locations_and_facts(cases, library, physical):
    by_id = {doc.document_id: doc for doc in library[1]}
    for case in cases:
        if case["expected_behavior"] != "answered":
            continue
        pages, facts = set(), []
        for group in case["required_evidence_groups"]:
            assert group["any_of"]
            for ref in group["any_of"]:
                d = by_id[ref["document_id"]]
                assert (
                    d.document_id in case["allowed_sources"]
                    and d.visibility == "public"
                )
                assert not case["region"] or case["region"] == d.region
                assert (
                    not case["applicable_object"]
                    or case["applicable_object"] == d.applicable_object
                )
                if "version" in case["tags"]:
                    dates = [
                        date.fromisoformat(s)
                        for s in re.findall(r"\d{4}-\d\d-\d\d", case["question"])
                    ]
                    assert len(dates) == 2
                else:
                    dates = [date.fromisoformat(case["effective_date"])]
                assert any(
                    d.effective_from <= day <= (d.effective_to or date.max)
                    for day in dates
                )
                table, leaves = physical[d.document_id]
                if d.filename.endswith(".pdf"):
                    pages.add(ref["page_number"])
                    text = leaves[ref["page_number"] - 1]
                elif d.filename.endswith(".pptx"):
                    text = leaves[ref["slide_number"] - 1]
                else:
                    text = "\n".join(leaves)
                    if d.filename.endswith(".xlsx"):
                        assert ref["sheet_name"] == "受理清单"
                assert ref["quote"] and ref["quote"] in text, case["case_id"]
                facts.append(text)
                for row in table[1:]:
                    if ref["quote"] in " ".join(row):
                        facts.append(f"{row[2]}个工作日")
        if "cross_page" in case["tags"]:
            assert pages == {1, 2}
        if "calculation" not in case["tags"]:
            assert all(
                any(point in fact for fact in facts)
                for point in case["gold_answer_points"]
            ), case["case_id"]


def test_computed_answers_from_source_rules(cases, physical):
    calendar = demo_calendar()
    inputs = set()
    for case in cases:
        if case["task_type"] not in {"subsidy", "working_day"}:
            continue
        (doc,) = case["allowed_sources"]
        text = "\n".join(physical[doc][1])
        if case["task_type"] == "subsidy":
            cost = Decimal(
                re.search(r"核定费用[^\d]*(\d+(?:\.\d+)?)元", case["question"])[1]
            )
            pct, cap = map(
                Decimal,
                re.search(
                    r"核定费用的(\d+)%计算，最高(\d+)元，按四舍五入", text
                ).groups(),
            )
            params = (cost, pct, cap)
            answer = min(cost * pct / 100, cap).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            assert Decimal(case["gold_answer_points"][0].removesuffix("元")) == answer
        else:
            days = int(re.search(r"受理后(\d+)个工作日办结，受理日不计入", text)[1])
            start = date.fromisoformat(case["effective_date"])
            params = (start, days)
            eligible = sorted(d for d, work in calendar.items() if work and d > start)
            assert eligible[days - 1].isoformat() in case["gold_answer_points"]
        assert params not in inputs
        inputs.add(params)
    assert len(inputs) == 28


def test_negative_policy_scopes(cases, library, physical):
    for c in cases:
        if c["expected_behavior"] != "refused":
            continue
        day = date.fromisoformat(c["effective_date"])
        local = [
            d
            for d in library[1]
            if d.service_item == c["service_item"] and d.region in (c["region"], "市级")
        ]
        matching = [
            d
            for d in local
            if d.applicable_object == c["applicable_object"]
            and d.effective_from <= day <= (d.effective_to or date.max)
        ]
        if c["reason_code"] == "REPEALED":
            assert not matching and any(
                d.status == "EXPIRED" and d.effective_to < day for d in local
            )
        if c["reason_code"] == "CONFLICT":
            assert len(matching) == len({d.document_family_id for d in matching}) == 2
            assert all(
                d.visibility == "public" and d.status == "ACTIVE" for d in matching
            )
            assert len({physical[d.document_id][0][1][2] for d in matching}) == 2
        if c["task_type"] == "object_mismatch":
            assert local and not matching
        if "acl" in c["tags"]:
            assert matching and all(d.visibility == "restricted" for d in matching)


def test_rejects_output_link(tmp_path):
    unrelated = tmp_path / "keep.txt"
    unrelated.write_text("unrelated")
    (tmp_path / "LC001-v1.csv").symlink_to(unrelated)
    with pytest.raises(ValueError, match="symlink"):
        build_corpus(tmp_path)
    assert unrelated.read_text() == "unrelated"


@pytest.mark.parametrize("split", ["dev", "test"])
def test_reads_only_requested_partition(library, split):
    script = """
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / 'backend')]
from evaluation.civic_cases import build_cases, freeze_hashes, FROZEN_HASHES
from rag_app.core.models import Document

path, split = sys.argv[1:]
docs = tuple(Document.model_validate(d) for d in json.loads(Path(path).read_bytes()))
cases = build_cases(docs, split=split)
assert freeze_hashes(docs, cases)[split] == FROZEN_HASHES[split]
assert all(c['split'] == split for c in cases)
other = "evaluation.corpus_heldout" if split == "dev" else "evaluation.corpus_development"
assert other not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", script, str(library[0] / "manifest.json"), split],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    )


def test_unknown_partition_is_rejected(library):
    with pytest.raises(ValueError, match="split"):
        build_cases(library[1], split="unlisted")


def test_no_gold_in_runtime_catalog_or_shared_aliases(cases, library):
    def normalized(value):
        return "".join(c for c in unicodedata.normalize("NFKC", value) if c.isalnum())

    manifest = (library[0] / "manifest.json").read_text(encoding="utf8")
    assert len({normalized(c["question"]) for c in cases}) == 240
    for case in cases:
        assert case["question"] not in manifest and case["case_id"] not in manifest
        assert not any(point in manifest for point in case["gold_answer_points"])
    names = {}
    for split in ("dev", "test"):
        programs = {c["service_item"] for c in cases if c["split"] == split}
        names[split] = {
            normalized(value)
            for d in library[1]
            if d.service_item in programs
            for value in (d.service_item, d.title, *d.aliases)
        }
    assert names["dev"].isdisjoint(names["test"])
