from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Options, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

TITLE = "备件交接说明"
PARTS = "型号,防尘罩颜色,机架材质,重量（kg）\nXR28,银白,碳钢,4\nXR28-T,灰色,铝,6\n"


def query(question, body=PARTS, *, mode="hybrid"):
    data = body.encode()
    doc = Document(
        document_id="guide", document_number="Z-01", document_family_id="service",
        document_version="1", source_hash=sha256(data).hexdigest(), domain="equipment",
        filename="guide.csv" if "," in body.splitlines()[0] else "guide.txt", title=TITLE,
    )
    bench = Workbench((parse_document(doc, data),), options=Options(mode=mode), today=date(2026, 5, 1))
    result = bench.ask(Query(domain="equipment", question=question))
    assert result.retrieval.context
    return result.answer


def uncovered(answer):
    assert answer.status == "refused" and answer.reason_code == "UNCOVERED"
    assert not (answer.claims or answer.citations or answer.verified)


@pytest.mark.parametrize("mode", ["dense", "bm25", "hybrid"])
@pytest.mark.parametrize("field", ["出厂批次", "装箱地点", "校准周期", "电池颜色"])
@pytest.mark.parametrize("lead", ["", "查Z-01，", f"按《{TITLE}》，"])
def test_right_model_is_insufficient_without_the_requested_attribute(mode, field, lead):
    uncovered(query(f"{lead}XR28的{field}是什么？", mode=mode))


@pytest.mark.parametrize(("question", "expected"), [
    ("XR28的机架材质是什么？", [("机架材质", "碳钢")]),
    (f"按《{TITLE}》，XR28的机架材质是什么？", [("机架材质", "碳钢")]),
    ("XR28的机架材质和防尘罩颜色是什么？", [("防尘罩颜色", "银白"), ("机架材质", "碳钢")]),
    ("表中XR28的防尘罩颜色是什么？", [("防尘罩颜色", "银白")]),
    ("XR28的颜色？", [("防尘罩颜色", "银白")]),
    ("XR28有哪些参数？", [("防尘罩颜色", "银白"), ("机架材质", "碳钢"), ("重量", "4")]),
])
def test_only_project_the_requested_columns_unless_the_question_asks_for_all(question, expected):
    answer = query(question)
    assert answer.verified and all(c.object == "XR28" for c in answer.claims)
    assert [(c.attribute, c.value) for c in answer.claims] == expected


@pytest.mark.parametrize("lead", [f"根据《{TITLE}》", "请查备件交接说明", "按Z-01"])
def test_a_title_or_boilerplate_phrase_is_not_a_fact(lead):
    generic = "备件交接说明。备件交接需要双方签名。上报信息应以原始表单为准。"
    question = lead + "，封条编号需要填写在哪里？"
    uncovered(query(question, generic))
    rule = "封条编号填写在箱盖标签处。"
    answer = query(question, generic + rule)
    assert answer.verified
    assert [c.original_quote for c in answer.claims] == [rule]


def test_match_each_parallel_instruction_in_its_own_sentence():
    body = "包装前请确认贴纸完好。内箱封条编号填写在封面。外箱编号写在右下角。"
    answer = query("内箱封条编号和外箱编号分别写在哪里？", body)
    assert answer.verified
    assert [c.original_quote for c in answer.claims] == ["内箱封条编号填写在封面。", "外箱编号写在右下角。"]


def test_prose_cannot_answer_a_different_components_color():
    uncovered(query("XR28的电池颜色是什么？", "XR28的防尘罩颜色是银白。"))


def test_every_requested_column_must_exist_for_each_model():
    data = PARTS.replace("灰色,铝", "灰色,")
    uncovered(query("XR28和XR28-T的机架材质和防尘罩颜色分别是什么？", data))
    uncovered(query("XR28的机架材质和封装日期分别是什么？"))


def test_an_unclassified_topic_can_identify_a_printed_instruction_row():
    data = "工序,工位,作业要求\n内箱封条检查,仓库,核对编号\n外箱检查,装车口,验明封条\n"
    answer = query("内箱封条检查在哪个工位完成？", data)
    assert answer.verified
    assert [(c.object, c.value) for c in answer.claims] == [("内箱封条检查", "仓库")]


def test_repeated_substring_in_several_columns_is_ambiguous():
    data = PARTS.replace("机架材质", "底座颜色")
    uncovered(query("XR28的颜色是什么？", data))


def test_unrelated_fields_do_not_answer_a_question_about_a_named_row():
    data = "工序,工位,作业要求\n内箱封条检查,仓库,核对编号\n外箱检查,装车口,验明封条\n"
    uncovered(query("内箱封条检查的托盘产地是什么？", data))


@pytest.mark.parametrize("lead", ["", "查Z-01，", f"按照《{TITLE}》，"])
def test_quantity_question_selects_the_requested_column(lead):
    data = "型号,运输箱数量,机架材质\nXR28,2,碳钢\n"
    answer = query(f"{lead}XR28的运输箱数量是多少？", data)
    assert answer.verified
    assert [(c.attribute, c.value) for c in answer.claims] == [("运输箱数量", "2")]


def test_distinct_filing_issues_do_not_merge_on_a_generic_category():
    lost = "发票遗失时，可用原始支付凭证补交报修材料。"
    other = "托运材料应附承运凭证。归档材料保管三年。"
    answer = query("发票遗失可以用哪种凭证补交报修材料？", other + lost)
    assert answer.verified
    assert [c.original_quote for c in answer.claims] == [lost]


def test_keep_the_restriction_and_the_rule_for_different_records():
    rule = "发票遗失时，可以补交原始支付凭证。"
    condition = "照片材料不能代替支付凭证。"
    answer = query("发票遗失可否补交支付凭证，照片材料可以代替吗？", rule + condition)
    assert answer.verified
    assert [c.original_quote for c in answer.claims] == [rule, condition]


def test_lost_invoice_needs_more_than_a_generic_list_and_keeps_a_restriction():
    question = "发票遗失时可以用哪种凭证补交报修材料？"
    uncovered(query(question, "托运材料中应有承运凭证。"))
    rule = "发票遗失时，可用支付凭证代替。"
    restriction = "手机截图不能用作凭证。"
    answer = query(question, rule + restriction)
    assert answer.verified
    assert [c.original_quote for c in answer.claims] == [rule, restriction]


def test_multiple_model_answers_keep_their_own_rows():
    answer = query("XR28和XR28-T的运输箱数量分别是多少？",
                   "型号,运输箱数量,支架颜色\nXR28,3,红色\nXR28-T,2,白色\n")
    assert answer.verified
    assert {(c.object, c.attribute, c.value) for c in answer.claims} == {
        ("XR28", "运输箱数量", "3"), ("XR28-T", "运输箱数量", "2"),
    }


def test_explicit_row_can_use_a_header_containing_a_common_prompt_word():
    data = "工序,工位,作业要求\n内箱封条检查,仓库,核对编号\n外箱检查,装车口,验明封条\n"
    answer = query("内箱封条检查的作业要求是什么？", data)
    assert answer.verified and [(c.attribute, c.value) for c in answer.claims] == [("作业要求", "核对编号")]
