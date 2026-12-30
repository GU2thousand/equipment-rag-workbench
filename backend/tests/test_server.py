import json
import secrets
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from rag_app.core.server import demo_app, main


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for name in ("PG_DSN", "PG_SCHEMA", "REDIS_URL", "STAFF_TOKEN", "PUBLISH_TOKEN"):
        monkeypatch.delenv("CIVIC_" + name, raising=False)
    monkeypatch.setattr(
        "uvicorn.run", lambda *args, **kwargs: pytest.fail("unexpected listener")
    )


def test_cli_help_and_required_database(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for command in ("serve", "seed", "migrate", "publish-evaluation"):
        assert command in help_text
    assert main(["migrate"]) != 0
    assert "CIVIC_PG_DSN" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args", [["--host", "0.0.0.0"], ["--port", "0"], ["--port", "65536"]]
)
def test_unsafe_bind_is_rejected(args):
    with pytest.raises(SystemExit) as exc:
        main(["serve", *args])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "name, value",
    [
        ("PG_DSN", "postgresql://127.0.0.1/db?hostaddr=203.0.113.1"),
        ("PG_DSN", "postgresql://remote.invalid/db"),
        ("PG_DSN", ""),
        ("PG_SCHEMA", "stale_setting"),
        ("REDIS_URL", "redis://remote.invalid/0"),
        ("REDIS_URL", "redis://127.0.0.1/0?host=remote.invalid"),
    ],
)
def test_invalid_configuration_stops_before_seed(tmp_path, name, value, monkeypatch):
    monkeypatch.setenv("CIVIC_" + name, value)
    assert main(["serve", "--root", str(tmp_path)]) != 0
    assert not list(tmp_path.iterdir())


def test_ambiguous_credentials_rejected_without_disclosure(
    tmp_path, monkeypatch, capsys
):
    token = secrets.token_urlsafe()
    monkeypatch.setenv("CIVIC_STAFF_TOKEN", token)
    monkeypatch.setenv("CIVIC_PUBLISH_TOKEN", token)
    assert main(["serve", "--root", str(tmp_path)]) != 0
    output = capsys.readouterr()
    assert token not in output.err + output.out
    assert not list(tmp_path.iterdir())


def test_ocr_must_be_available_if_requested(tmp_path, monkeypatch, capsys):
    def missing():
        raise RuntimeError("untrusted provider detail")

    monkeypatch.setattr("rag_app.core.local_ocr.AppleVisionOCR", missing)
    assert main(["serve", "--root", str(tmp_path), "--local-ocr"]) != 0
    message = capsys.readouterr().err
    assert "OCR" in message and "untrusted provider detail" not in message
    assert not list(tmp_path.iterdir())


def test_refuse_symbolic_asset_directory(tmp_path):
    external = tmp_path / "outside"
    external.mkdir()
    (tmp_path / "corpus").symlink_to(external, target_is_directory=True)
    assert main(["seed", "--root", str(tmp_path)]) != 0
    assert not list(external.iterdir())


def test_local_demo(tmp_path, monkeypatch):
    staff, publisher = secrets.token_urlsafe(), secrets.token_urlsafe()
    monkeypatch.setenv("CIVIC_STAFF_TOKEN", staff)
    monkeypatch.setenv("CIVIC_PUBLISH_TOKEN", publisher)
    assert main(["seed", "--root", str(tmp_path)]) == 0
    docs = json.loads((tmp_path / "corpus/manifest.json").read_bytes())
    assert len(docs) == 420
    assert len(list((tmp_path / "parsed").glob("*.json"))) == 420
    restricted = next(doc for doc in docs if doc["visibility"] == "restricted")
    with TestClient(demo_app(tmp_path)) as client:
        assert client.get("/v1/health").json()["date"] == "2026-10-01"
        assert client.get("/v1/evaluation").json() == {
            "mode": "unavailable",
            "stages": [],
        }
        path = "/v1/documents/" + restricted["document_id"] + "/original"
        assert client.get(path).status_code == 404
        assert client.get("/v1/me").json() == {
            "authenticated": False,
            "can_publish": False,
        }
        for token, can_publish in ((staff, False), (publisher, True)):
            headers = {"Authorization": "Bearer " + token}
            assert client.get("/v1/me", headers=headers).json() == {
                "authenticated": True,
                "can_publish": can_publish,
            }
            response = client.get(path, headers=headers)
            assert response.status_code == 200
            assert sha256(response.content).hexdigest() == restricted["source_hash"]
        assert client.get(path).status_code == 404


def _write_json(path, data):
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def _experiment(directory, split="dev", *, corrupt=None):
    size = 80 if split == "dev" else 160
    stages, publication = {}, {}
    for i in range(5):
        key = f"S{i}"
        stages[key] = {
            "total": size,
            "pass": size - 3,
            "fail": 1,
            "pending": 1,
            "error": 1,
            "retrieval": {
                "final": {"recall@5": {"value": 0.625}, "mrr@5": {"value": None}}
            },
            "timing": {"p95_ms": 12.5},
            "internal": "omitted",
        }
        statuses = ["pending", "fail", "error"] + ["pass"] * (size - 3)
        publication[key] = [
            {
                "case_id": f"{j:04d}",
                "status": status,
                "metrics": {"recall5": None, "mrr5": None, "latency_ms": 12.5},
            }
            for j, status in enumerate(statuses, 1)
        ]
    if corrupt:
        corrupt(stages, publication)
    manifest = {
        "split": split,
        "cases": size,
        "smoke": False,
        "freeze_sha256": "1" * 64,
        "summary_sha256": _write_json(directory / "summary.json", {"stages": stages}),
        "publication_sha256": _write_json(directory / "publication.json", publication),
    }
    _write_json(directory / "manifest.json", manifest)


def test_publish_and_serve_aggregate_only(tmp_path, monkeypatch):
    root = tmp_path / "demo"
    _experiment(tmp_path)
    args = ["publish-evaluation", "--input", str(tmp_path), "--root", str(root)]
    assert main(args) == 0
    assert main(args) == 0
    expected = {
        "mode": "offline-synthetic-dev",
        "stages": [
            {
                "stage": f"S{i}",
                "total": 80,
                "passed": 77,
                "pending": 1,
                "errors": 1,
                "recall5": 0.625,
                "mrr5": None,
                "p95_ms": 12.5,
            }
            for i in range(5)
        ],
    }
    path = root / "approved-evaluation.json"
    assert json.loads(path.read_bytes()) == expected
    (tmp_path / "summary.json").write_text("{}")
    assert main(args) != 0
    assert json.loads(path.read_bytes()) == expected
    observed = {}

    def inspect_app(app, **options):
        observed.update(options)
        with TestClient(app) as client:
            observed["summary"] = client.get("/v1/evaluation").json()
            headers = {"Authorization": "Bearer " + secrets.token_urlsafe()}
            observed["unauthorized"] = client.get("/v1/me", headers=headers).status_code

    monkeypatch.setattr("uvicorn.run", inspect_app)
    assert main(["serve", "--root", str(root)]) == 0
    assert observed["host"] == "127.0.0.1" and observed["port"] == 28420
    assert observed["access_log"] is False
    assert observed["summary"] == expected
    assert observed["unauthorized"] == 401


def test_test_split_requires_freeze_digest_and_full_sample(tmp_path):
    _experiment(tmp_path, "test")
    root = tmp_path / "demo"
    args = ["publish-evaluation", "--input", str(tmp_path), "--root", str(root)]
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_bytes())
    for changes in (
        {"freeze_sha256": None},
        {"freeze_sha256": "invalid"},
        {"cases": 80},
    ):
        _write_json(path, manifest | changes)
        assert main(args) != 0
    _write_json(path, manifest)
    assert main(args) == 0
    summary = json.loads((root / "approved-evaluation.json").read_bytes())
    assert summary["mode"] == "offline-synthetic-test"
    assert [row["total"] for row in summary["stages"]] == [160] * 5


def test_serve_rejects_raw_data_in_approved_file(tmp_path, capsys):
    path = tmp_path / "approved-evaluation.json"
    _write_json(path, {"mode": "unavailable", "stages": [], "raw": "sensitive-text"})
    assert main(["serve", "--root", str(tmp_path)]) != 0
    assert "sensitive-text" not in capsys.readouterr().err
    assert not (tmp_path / "corpus").exists()


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda stages, rows: stages["S2"].update(total=79),
        lambda stages, rows: stages["S0"]["timing"].update(p95_ms=float("nan")),
        lambda stages, rows: stages["S0"]["retrieval"]["final"]["recall@5"].update(
            value=1.5
        ),
        lambda stages, rows: rows["S3"][0].update(status="pass"),
        lambda stages, rows: rows["S3"][0].update(case_id="0002"),
        lambda stages, rows: rows["S4"][0]["metrics"].update(raw="secret-body"),
        lambda stages, rows: rows["S4"].pop(),
    ],
)
def test_reject_invalid_measurements(tmp_path, corrupt, capsys):
    _experiment(tmp_path, corrupt=corrupt)
    root = tmp_path / "demo"
    assert (
        main(["publish-evaluation", "--input", str(tmp_path), "--root", str(root)]) != 0
    )
    assert not (root / "approved-evaluation.json").exists()
    assert "secret-body" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "changes",
    [
        {"smoke": True},
        {"split": "other"},
        {"cases": 1},
        {"publication_sha256": None},
    ],
)
def test_reject_incomplete_or_unapproved_experiments(tmp_path, changes):
    _experiment(tmp_path)
    manifest = tmp_path / "manifest.json"
    _write_json(manifest, json.loads(manifest.read_bytes()) | changes)
    root = tmp_path / "demo"
    assert (
        main(["publish-evaluation", "--input", str(tmp_path), "--root", str(root)]) != 0
    )
    assert not (root / "approved-evaluation.json").exists()
