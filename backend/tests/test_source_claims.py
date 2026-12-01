from rag_app.source_claims import validate_numeric_lines


def test_every_numeric_line_requires_an_exact_excerpt_from_requested_figure():
    target = {
        "citation_id": "c1", "requested_source": True,
        "text": "图2-A\n坐标 (2, 0)\n坐标 (0, 5)",
    }
    supplement = {"citation_id": "c2", "requested_source": False, "text": "图2-A\n坐标 (0, 5)"}
    lines = ["右端为 (2 bar, 0 L/min)", "左端为 (0 bar, 5 L/min)"]
    claims = [{"line": lines[0], "citation_id": "c1", "quote": "坐标 (2, 0)"},
              {"line": lines[1], "citation_id": "c1", "quote": "坐标 (0, 5)"}]
    result = {"answer": f"{lines[0]} [c1]\n{lines[1]} [c1]", "citations": [target, supplement]}
    assert validate_numeric_lines({"numeric_claims": claims}, "读取图2-A", result) is None
    assert validate_numeric_lines({"numeric_claims": claims[:1]}, "读取图2-A", result) == "numeric_line_coverage"
    assert validate_numeric_lines({"numeric_claims": claims}, "读取图2-B", result) == "figure_not_identified"
    result["answer"] = f"{lines[0]} [c1]\n{lines[1]} [c2]"
    claims[1]["citation_id"] = "c2"
    assert validate_numeric_lines({"numeric_claims": claims}, "读取图2-A", result) == "numeric_line_wrong_source"
