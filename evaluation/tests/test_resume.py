
from evaluation.runtime import resume_cases


def test_resume_skips_only_successful_cases():
    cases = [{"case_id": str(i)} for i in range(4)]
    records = {"0": {"execution": "ok"}, "1": {"execution": "http_error"}, "2": {"execution": "timeout"}}
    assert [row["case_id"] for row in resume_cases(cases, records)] == ["1", "2", "3"]
