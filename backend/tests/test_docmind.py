import json
from unittest.mock import Mock

import pytest

from rag_app.docmind import DocMindClient, ProviderError


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"fixture")
    sdk = Mock()
    sdk.submit.return_value = {"Data": {"Id": "job-1"}}
    sdk.status.return_value = {"Data": {"Status": "Success"}}
    sdk.result.return_value = {"Data": {"Layouts": [{"text": "one"}]}}
    client = DocMindClient(sdk, tmp_path / "docmind", interval=0, timeout=0)
    return source, sdk, client


def test_missing_access_key():
    with pytest.raises(ProviderError, match="这不是百炼 Key"):
        DocMindClient.from_settings({}, None)


def test_saves_job_and_hash(setup):
    source, _, client = setup
    client.submit(source, "abc")
    job = json.loads((source.parent / "docmind/job.json").read_text())
    assert job["job_id"] == "job-1"
    assert job["sha256"] == "abc"


def test_uncertain_submission_is_never_retried(setup):
    source, sdk, client = setup
    sdk.submit.side_effect = TimeoutError("fixture")
    for _ in range(2):
        with pytest.raises(ProviderError):
            client.submit(source, "abc")
    sdk.submit.assert_called_once()
    assert (source.parent / "docmind/submission-uncertain.json").is_file()


def test_capitalized_fail_stops_polling_and_skips_download(setup):
    source, sdk, client = setup
    sdk.status.return_value = {"Data": {"Status": "Fail"}}
    with pytest.raises(ProviderError, match="解析失败"):
        client.parse(source, "abc")
    sdk.status.assert_called_once_with("job-1")
    sdk.result.assert_not_called()


def test_downloads_137_layouts_in_two_pages(setup):
    source, sdk, client = setup
    sdk.result.side_effect = [
        {"Data": {"Layouts": [{"text": str(i)} for i in range(100)]}},
        {"Data": {"Layouts": [{"text": str(i)} for i in range(100, 137)]}},
    ]
    assert len(client.parse(source, "abc")) == 137
    assert [call.args for call in sdk.result.call_args_list] == [
        ("job-1", 0, 100), ("job-1", 100, 100),
    ]


def test_empty_layouts_are_rejected(setup):
    source, sdk, client = setup
    sdk.result.return_value = {"Data": {"Layouts": []}}
    with pytest.raises(ProviderError, match="结果为空"):
        client.parse(source, "abc")
    assert not (source.parent / "docmind/layouts.json").exists()


def test_reuses_job_if_source_is_unchanged(setup):
    source, sdk, client = setup
    assert client.submit(source, "abc") == client.submit(source, "abc")
    sdk.submit.assert_called_once()
