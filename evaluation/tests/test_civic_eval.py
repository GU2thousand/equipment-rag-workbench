import gzip
import json
import subprocess
import sys
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.pipeline import Workbench

from evaluation import civic_eval
from evaluation.civic_cases import freeze_hashes
from evaluation.civic_stages import THRESHOLDS, development, stages


def _case(number: int) -> dict:
    return {
        "case_id": f"DEMO-{number}", "split": "dev",
        "question": f"第{number}次询问，云溪区雨棚改造需要什么材料？",
        "expected_behavior": "answered", "reason_code": "OK",
        "region": "隐藏标签", "allowed_sources": ["demo"], "forbidden_sources": ["private"],
        "gold_answer_points": ["示例清单"],
        "required_evidence_groups": [{"any_of": [{"document_id": "demo", "quote": "示例清单"}]}],
    }


@pytest.fixture
def development_only(monkeypatch):
    raw = "<html><body><p>首次申请须提交示例清单。</p><p>受理后五个工作日办结。</p></body></html>".encode()
    demo = Document(
        document_id="demo", document_family_id="area", document_number="云〔2026〕21号",
        document_version="v1", title="雨棚改造", service_item="雨棚改造", region="云溪区",
        effective_from=date(2026, 1, 1), source_hash=sha256(raw).hexdigest(), filename="demo.html",
        source_reference="synthetic://demo/guide",
    )
    cases = [_case(1), _case(2)]

    def build(directory):
        directory.mkdir()
        (directory / demo.filename).write_bytes(raw)
        return (demo,)

    def labels(documents, *, split):
        assert split == "dev"
        return cases

    monkeypatch.setattr(civic_eval, "build_corpus", build)
    monkeypatch.setattr(civic_eval, "build_cases", labels)
    monkeypatch.setattr(civic_eval, "FROZEN_HASHES", freeze_hashes((demo,), cases))
    monkeypatch.setattr(civic_eval, "COUNTS", {"dev": len(cases), "test": 160})


def test_registered_controls():
    arms = development()
    assert len(arms) == len(set(arms.values()))
    assert {arm.strategy for arm in arms.values()} == {"window", "row", "parent", "title", "summary", "questions"}
    assert {a.final_k for a in arms.values() if a.selection == "fixed" and a.verify} == {5, 6, 7}
    assert {a.selection for a in arms.values() if a.verify} == {"fixed", "priority", "coverage", "dynamic"}
    assert all(a.version_filter and a.top_k == 10 and a.max_chars == 6000 for a in arms.values())
    assert all(stages(t)[name] in set(arms.values()) for t in THRESHOLDS for name in stages(t))
    with pytest.raises(ValueError):
        stages(0.5)


@pytest.fixture
def provider_source(tmp_path, monkeypatch):
    root = Path(civic_eval.__file__).resolve().parents[1]
    for folder in ("evaluation", "backend/rag_app", "backend/rag_app/core", "backend/rag_app/parsers"):
        target = tmp_path / folder
        target.mkdir(parents=True)
        for module in (root / folder).glob("*.py"):
            if module.name != "provider.py":
                (target / module.name).touch()
    for file in ("pyproject.toml", "uv.lock"):
        (tmp_path / "backend" / file).touch()
    monkeypatch.setattr(civic_eval, "__file__", str(tmp_path / "evaluation/civic_eval.py"))
    return tmp_path / "backend/rag_app/core/provider.py"


@pytest.mark.parametrize("module", [
    "rag_app/core/procedures.py", "rag_app/core/equipment.py", "rag_app/core/__init__.py", "rag_app/__init__.py",
    "rag_app/embedding.py", "rag_app/rerank.py", "rag_app/vectorstore.py",
    "rag_app/parsers/csv_parser.py", "pyproject.toml", "uv.lock",
])
def test_transitive_import_changes_invalidate_the_lock(provider_source, module):
    provider_source.touch()
    path = provider_source.parents[2] / module
    assert path.is_file()
    before = civic_eval._protocol()
    path.write_bytes(b"revision = 2\n")
    after = civic_eval._protocol()
    assert before["code_sha256"] != after["code_sha256"]
    assert after["sources"]["backend/" + module] == sha256(path.read_bytes()).hexdigest()


def test_protocol_covers_the_modules_loaded_by_the_offline_entry_point():
    check = r"""
import sys
from hashlib import sha256
from pathlib import Path
from evaluation import civic_eval
from rag_app.core.models import Document

raw = b"item,value\ndemo,1\n"
doc = Document(document_id="demo", document_family_id="demo", document_number="test",
               document_version="1", title="Synthetic", source_hash=sha256(raw).hexdigest(), filename="audit.csv")
civic_eval.parse_document(doc, raw, retries=0)
assert "rag_app.parsers.csv_parser" in sys.modules
root = Path(civic_eval.__file__).resolve().parents[1]
files = {Path(module.__file__).resolve().relative_to(root).as_posix()
         for name, module in sys.modules.copy().items()
         if name.split('.')[0] in {'rag_app', 'evaluation'} and getattr(module, '__file__', None)}
assert files.issubset(civic_eval._protocol()['sources']), sorted(files - civic_eval._protocol()['sources'].keys())
"""
    subprocess.run([sys.executable, "-c", check], check=True)


def test_protocol_covers_split_builders_and_parser_dependencies():
    protocol = civic_eval._protocol()
    assert {"evaluation/corpus_development.py", "evaluation/corpus_heldout.py"} <= protocol["sources"].keys()
    assert {"pypdf", "fastapi", "python-dotenv"} <= protocol["dependencies"].keys()


def test_protocol_requires_provider_source(provider_source):
    with pytest.raises(FileNotFoundError) as exc:
        civic_eval._protocol()
    assert Path(exc.value.filename) == provider_source


def test_provider_bytes_change_code_digest(provider_source):
    source = b"version = 1\r\n"
    provider_source.write_bytes(source)
    before = civic_eval._protocol()
    provider_source.write_bytes(b"version = 2\r\n")
    after = civic_eval._protocol()
    assert before["code_sha256"] != after["code_sha256"]
    assert before["sources"]["backend/rag_app/core/provider.py"] == sha256(source).hexdigest()


@pytest.mark.usefixtures("development_only")
def test_real_pipeline_and_freeze(tmp_path):
    dev = tmp_path / "dev"
    civic_eval.main(["dev", "--out", str(dev)])
    manifest = json.loads((dev / "manifest.json").read_bytes())
    result = json.loads((dev / "summary.json").read_bytes())
    assert manifest["attempts"] == manifest["planned_attempts"] == len(development()) * 2
    assert manifest["order"][:5] == ["S0", "S1", "S2", "S3", "S4"]
    assert result["paired"]["S3->S4"]["total"] == 2
    publication = (dev / "publication.json").read_bytes()
    assert sha256(publication).hexdigest() == manifest["publication_sha256"]
    public = json.loads(publication)
    assert list(public) == ["S0", "S1", "S2", "S3", "S4"]
    assert all(set(row) == {"case_id", "status", "metrics"} for arm in public.values() for row in arm)
    assert all(set(row["metrics"]) == {"recall5", "mrr5", "latency_ms"} for arm in public.values() for row in arm)
    assert public["S4"][0]["case_id"] == "0001"
    assert public["S4"][0]["status"] == "pass"
    assert public["S4"][0]["metrics"]["recall5"] == 1.0
    for name in manifest["order"]:
        report = result["stages"][name]
        assert report["total"] == report["attempts"] == 2
        assert report["error"] == report["pending"] == 0
        assert report["usage"]["cost_usd"] == 0 and report["usage"]["token_usage"] is None
        path = dev / f"{name}.jsonl.gz"
        assert report["rows_sha256"] == sha256(path.read_bytes()).hexdigest()
        with gzip.open(path, "rt") as stream:
            records = [json.loads(line) for line in stream]
        assert [r["case_id"] for r in records] == ["DEMO-1", "DEMO-2"]
        assert report["timing"]["p95_ms"] == max(r["elapsed_ms"] for r in records)
        assert report["timing"]["ttft_ms"] is None
        assert all(r["options_sha256"] == report["options_sha256"] for r in records)
        if name == "S0":
            assert all(not item["parent_id"] for item in records[0]["prediction"]["context"])
        if name == "S1":
            assert len(records[0]["prediction"]["context"][0]["members"]) == 2
    assert result["stages"]["S3"]["verified"] == 0
    assert result["stages"]["S4"]["verified"] == 2
    assert result["stages"]["S4"]["pass"] == 2
    assert result["stages"]["S0"]["lane_nonempty"]["bm25"] == 0
    assert result["stages"]["S3"]["lane_nonempty"]["bm25"] == 2
    assert result["stages"]["S3"]["lane_nonempty"]["reranked"] == 2
    assert result["stages"]["S4_no_rerank"]["lane_nonempty"]["reranked"] == 0
    lock = dev / "freeze.json"
    civic_eval.main(["freeze", "--dev", str(dev), "--threshold", "0.25"])
    data = json.loads(lock.read_bytes())
    assert data["dev_arms"]["S3"] == "S3_t25"
    assert data["stages"]["S4"]["threshold"] == 0.25
    with pytest.raises(SystemExit):
        civic_eval.main(["freeze", "--dev", str(dev), "--threshold", "0.10"])
    assert json.loads(lock.read_bytes()) == data
    out = tmp_path / "untouched"
    lock.write_text(json.dumps({**data, "threshold": 0.10}))
    with pytest.raises(SystemExit):
        civic_eval.main(["test", "--lock", str(lock), "--confirm-test", "--out", str(out)])
    assert not out.exists()
    lock.write_text(json.dumps(data))
    (dev / "S4.jsonl.gz").write_bytes(b"changed")
    with pytest.raises(SystemExit):
        civic_eval.main(["test", "--lock", str(lock), "--confirm-test", "--out", str(out)])
    assert not out.exists()


@pytest.mark.usefixtures("development_only")
def test_smoke_cannot_authorize_test_or_overwrite(tmp_path):
    out = tmp_path / "smoke"
    args = ["dev", "--out", str(out), "--limit", "1"]
    civic_eval.main(args)
    before = (out / "manifest.json").read_bytes()
    with pytest.raises(SystemExit):
        civic_eval.main(args)
    with pytest.raises(SystemExit):
        civic_eval.main(["freeze", "--dev", str(out), "--threshold", "0"])
    assert not (out / "freeze.json").exists()
    assert before == (out / "manifest.json").read_bytes()


@pytest.mark.parametrize("flags", [[], ["--confirm"], ["--confirm-test", "--limit", "1"]])
def test_test_split_requires_explicit_confirmation_and_full_batch(tmp_path, flags, monkeypatch):
    monkeypatch.setattr(civic_eval, "build_cases", lambda *_a, **_kw: pytest.fail("premature label access"))
    out = tmp_path / "missing"
    with pytest.raises(SystemExit) as exc:
        civic_eval.main(["test", "--out", str(out), "--lock", str(tmp_path / "freeze.json"), *flags])
    assert exc.value.code == 2
    assert not out.exists()


def test_failure_does_not_skip_questions_or_leak_labels(monkeypatch, tmp_path):
    received = []
    original = Workbench.ask

    def ask(self, query):
        received.append(query)
        if len(received) == 1:
            raise TimeoutError("sensitive exception detail")
        return original(self, query)

    monkeypatch.setattr(Workbench, "ask", ask)
    cases = [_case(1), _case(2)]
    path = tmp_path / "results.jsonl.gz"
    summary, outcomes = civic_eval.run_stage(path, stages(0)["S0"], (), cases)
    assert received == [Query(question=c["question"]) for c in cases]
    assert summary["error"] == 1 and summary["fail"] == 1 and summary["attempts"] == 2
    assert len(outcomes) == 2
    assert summary["metrics"]["all_correct"]["denominator"] == 2
    with gzip.open(path, "rt") as stream:
        data = stream.read()
    assert "sensitive exception detail" not in data
    assert json.loads(data.splitlines()[0])["exception"] == "TimeoutError"


def test_stage_distinguishes_io_errors_from_defects_and_continues(monkeypatch, tmp_path, capsys, caplog):
    cases = [_case(1), _case(2), _case(3)]
    original = Workbench.ask

    def ask(self, query):
        if query.question == cases[0]["question"]:
            raise TimeoutError("private timeout detail")
        if query.question == cases[1]["question"]:
            raise AssertionError("private assertion detail")
        return original(self, query)

    monkeypatch.setattr(Workbench, "ask", ask)
    path = tmp_path / "records.jsonl.gz"
    summary, outcomes = civic_eval.run_stage(path, stages(0)["S0"], (), cases)
    with gzip.open(path, "rt") as stream:
        records = [json.loads(line) for line in stream]
    assert summary["attempts"] == summary["metrics"]["all_correct"]["denominator"] == len(outcomes) == 3
    assert summary["error"] == 2 and summary["returned"] == 1
    assert summary["exceptions"] == {"TimeoutError": 1, "AssertionError": 1}
    assert [row["exception_category"] for row in records] == ["io", "unexpected", None]
    assert records[2]["prediction"] is not None
    captured = capsys.readouterr()
    output = json.dumps([records, summary, outcomes]) + captured.out + captured.err + caplog.text
    for text in ("private timeout detail", "private assertion detail", "Traceback"):
        assert text not in output


def test_stage_propagates_keyboard_interrupt(monkeypatch, tmp_path):
    def interrupt(self, query):
        raise KeyboardInterrupt

    monkeypatch.setattr(Workbench, "ask", interrupt)
    with pytest.raises(KeyboardInterrupt):
        civic_eval.run_stage(tmp_path / "interrupted.jsonl.gz", stages(0)["S0"], (), [_case(1)])
