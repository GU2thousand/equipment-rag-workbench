import pytest

from rag_app.ledger import LedgerError, apply_ledger, calculate


def fixture(quote="授权人员复核", state="supported"):
    return {"status": "answered", "answer": "由授权人员复核 [c1]", "citations": ["c1"], "missing": "",
            "ledger": [{"text": "由授权人员复核", "evidence": [{"citation_id": "c1", "quote": quote}]}],
            "condition": {"state": state, "note": "条件明确"}, "calc": []}


def test_quote_must_exist_in_cited_chunk():
    with pytest.raises(LedgerError, match="摘录"):
        apply_ledger(fixture("没有的摘录"), [{"citation_id": "c1", "text": "由授权 人员复核"}])
    assert apply_ledger(fixture(), [{"citation_id": "c1", "text": "由授权 人员复核"}])["ledger"][0]["evidence"][0]["matched"]


@pytest.mark.parametrize("state", ["missing", "conflict"])
def test_unsupported_conditions_cannot_be_answered(state):
    with pytest.raises(LedgerError, match="条件"):
        apply_ledger(fixture(state=state), [{"citation_id": "c1", "text": "授权人员复核"}])


def test_ceil_div_mul_uses_decimal():
    value, _ = calculate("ceil_div_mul", {"minutes": 17, "unit": 30, "price": 100})
    assert value == "100"


@pytest.mark.parametrize(("op", "inputs"), [("div", {"a": 17, "b": 0}), ("eval", {"a": "1+2"})])
def test_invalid_operations_are_rejected(op, inputs):
    with pytest.raises(LedgerError):
        calculate(op, inputs)


def test_baseline_does_not_require_ledger_and_ledger_replaces_result():
    import json
    from rag_app.answering import validate_answer

    context = [{"citation_id": "c1", "text": "授权人员复核"}]
    data = fixture()
    baseline = {key: data[key] for key in ("status", "answer", "citations", "missing")}
    assert validate_answer(json.dumps(baseline), "stop", context)["answer"] == data["answer"]
    data["answer"] = "计算结果 {{calc1}} 元 [c1]"
    data["calc"] = [{"id": "calc1", "op": "ceil_div_mul",
                     "inputs": {"minutes": 17, "unit": 30, "price": 100}}]
    checked = validate_answer(json.dumps(data), "stop", context, "ledger")
    assert checked["answer"] == "计算结果 100 元 [c1]"
    assert checked["calc"][0]["result"] == "100"


def test_chained_calculations_accept_previous_result_and_reject_duplicate_ids():
    data = fixture()
    data["answer"] = "步骤 {{calc1}}，合计 {{calc2}} [c1]"
    data["calc"] = [
        {"id": "calc1", "op": "mul", "inputs": {"a": 3, "b": 4}},
        {"id": "calc2", "op": "add", "inputs": {"a": "{{calc1}}", "b": 5}},
    ]
    context = [{"citation_id": "c1", "text": "授权人员复核"}]
    assert apply_ledger(data, context)["answer"] == "步骤 12，合计 17 [c1]"
    data["calc"][1]["id"] = "calc1"
    with pytest.raises(LedgerError, match="编号"):
        apply_ledger(data, context)


def test_total_must_refer_to_final_step_not_subtotal():
    data = fixture()
    data["calc"] = [
        {"id": "calc1", "op": "add", "inputs": {"a": 10, "b": 20}},
        {"id": "calc2", "op": "add", "inputs": {"a": "calc1", "b": 5}},
    ]
    context = [{"citation_id": "c1", "text": "授权人员复核"}]
    data["answer"] = "合计 {{calc1}} [c1]"
    with pytest.raises(LedgerError, match="calc2"):
        apply_ledger(data, context)
    data["answer"] = "合计 {{calc2}} [c1]"
    assert apply_ledger(data, context)["answer"] == "合计 35 [c1]"
    assert calculate("add3", {"a": 10, "b": 20, "c": 5})[0] == "35"


def test_clarification_prompt_keeps_full_schema():
    from rag_app.answering import build_messages

    prompt = build_messages("question", [], [], "ledger")[0]["content"]
    assert '"status":"clarify","answer":"请补充' in prompt
    assert '"ledger":[],"condition":{"state":"missing"' in prompt


def test_verified_ledger_reference_is_included_in_displayed_sources():
    import json
    from rag_app.answering import AnswerError, validate_answer

    data = fixture()
    context = [{"citation_id": "c1", "text": "授权人员复核"},
               {"citation_id": "c2", "text": "工单签收"}]
    data["ledger"][0]["evidence"].append({"citation_id": "c2", "quote": "工单签收"})
    result = validate_answer(json.dumps(data), "stop", context, "ledger")
    assert [c["citation_id"] for c in result["citations"]] == ["c1", "c2"]
    data["ledger"][0]["evidence"][1]["citation_id"] = "c9"
    with pytest.raises(AnswerError, match="当前上下文"):
        validate_answer(json.dumps(data), "stop", context, "ledger")
