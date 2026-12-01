import pytest

from evaluation.runtime import ask_payload, create_run_dir, group_found, metric, rag_success, run_cases


def test_only_question_and_history_are_sent():
    case = {"question": "fixture", "conversation_history": [], "gold_answer_points": ["secret"]}
    assert ask_payload(case) == {"question": "fixture", "conversation_history": []}


def test_existing_directory_is_preserved(tmp_path):
    create_run_dir(tmp_path / "existing")
    with pytest.raises(FileExistsError):
        create_run_dir(tmp_path / "existing")


def test_three_consecutive_http_errors_stop():
    cases = [{"case_id": str(i), "question": "fixture"} for i in range(10)]
    results = list(run_cases(cases, lambda _: {"execution": "http_error"}))
    assert len(results) == 3


def test_null_is_excluded_from_numerator_and_denominator():
    assert metric([True, False, None]) == {"value": 0.5, "n": 2, "pending": 1, "total": 3}


def test_rag_success_requires_all_citations_and_handles_refusal():
    assert rag_success("answer", True, True, [True, False], True) is False
    assert rag_success("refuse", True, True, [], None) is True
    assert rag_success("answer", True, True, [True, None], True) is None


def test_any_of_group_counts_only_once_and_respects_block_boundary():
    evidence = {"e1": {"document_id": "D01", "locator": {"block_id": "D01-b1"}},
                "e2": {"document_id": "D01", "locator": {"block_id": "D01-b2"}}}
    assert group_found({"any_of": ["e1", "e2"]}, evidence,
                       [{"block_id": "D01-b1:part-1"}, {"block_id": "D01-b2"}]) is True
    assert group_found({"any_of": ["e1"]}, evidence, [{"block_id": "D01-b10"}]) is False
