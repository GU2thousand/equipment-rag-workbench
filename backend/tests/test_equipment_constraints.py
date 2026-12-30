from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench


def manual(text, key="guide", **fields):
    data = text.encode()
    extension = "csv" if text.startswith("型号,") else "md"
    document = Document(
        document_id=key, document_family_id="guide", document_version=key, document_number=key,
        title="分选装置操作指南", domain="equipment", filename=f"{key}.{extension}",
        source_hash=sha256(data).hexdigest(), **fields,
    )
    return parse_document(document, data)


def ask(question, text):
    sources = (manual(text),) if isinstance(text, str) else text
    result = Workbench(sources, today=date(2026, 6, 1)).ask(Query(domain="equipment", question=question))
    assert result.retrieval.context
    return result.answer


def refused(answer, reason="UNCOVERED"):
    assert answer.status == "refused" and answer.reason_code == reason
    assert not (answer.verified or answer.claims or answer.citations or answer.calculations)


@pytest.mark.parametrize(("attribute", "text"), [
    ("重量", "Z70净重为5kW。"),
    ("重量", "Z70重量待定，额定功率为5W。"),
    ("工作温度", "型号,工作温度（kg）\nZ70,7\n"),
    ("工作压力", "型号,工作压力（Pa）\nZ70,23.5至2.3\n"),
    ("工作压力", "Z70工作压力为45至30kPa。"),
    ("工作温度", "Z70工作温度为-3℃至-10℃。"),
    ("额定功率", "Z70额定功率为3kg，重量为5W。"),
    ("重量", "Z70重量为3kg，4kg。"),
])
def test_rejects_unbound_wrong_dimension_or_reversed_measurements(attribute, text):
    refused(ask(f"Z70的{attribute}是多少？", text))


@pytest.mark.parametrize("text", [
    "型号,工作温度（℃）\nZ70,-15至0\n", "Z70工作温度为-15至0℃。",
])
def test_signed_temperature_range_keeps_both_endpoints_and_unit(text):
    result = ask("Z70的工作温度是多少？", text)
    assert result.verified
    claim, = result.claims
    assert claim.value == "-15至0" and claim.unit in {"℃", "°C"}


COMPARE = "比较Z70和Z71的净重和额定功率。"


def test_each_model_requires_its_own_measurements():
    refused(ask(COMPARE, "Z70净重为4kg，Z71额定功率为9W。"))
    result = ask(COMPARE, "Z70净重为4kg，额定功率为7W。Z71净重为6kg，额定功率为9W。")
    assert result.verified
    assert {(c.object, c.attribute, c.value, c.unit) for c in result.claims} == {
        ("Z70", "重量", "4", "kg"), ("Z70", "额定功率", "7", "W"),
        ("Z71", "重量", "6", "kg"), ("Z71", "额定功率", "9", "W"),
    }
    assert result.answer.count("4kg") == result.answer.count("9W") == 1


def test_warranty_start_and_duration_cannot_be_shared_by_unrelated_objects():
    question = "对比主机和配件的质保期限和起算点。"
    refused(ask(question, "主机质保18个月。配件质保从签收之日起算。"))
    refused(ask(question, "主机质保18个月，配件质保从签收之日起算。"))
    result = ask(question, "主机质保18个月，自交付之日起算。配件质保6个月，自签收之日起算。")
    assert result.verified and {c.object for c in result.claims} == {"整机", "部件"}


@pytest.mark.parametrize("text", [
    "Z70净重为1.4kg。Z70重量为1.5kg。",
    "Z70重量为1.4kg，额定功率为6W。Z70重量为1.5kg，额定功率为6W。",
    "Z70重量为1.4kg。Z70重量为1.4g。",
    "Z70重量为1.4kg，重量为1.4g。",
])
def test_conflicting_measurements_cannot_both_be_verified(text):
    refused(ask("Z70的重量是多少？", text), "CONFLICT")


def test_conflict_scope_respects_date_and_equivalent_precision():
    old = manual("Z70重量为1.4kg。", "old", effective_from=date(2025, 1, 1),
                 effective_to=date(2025, 12, 31), status="DEPRECATED")
    new = manual("Z70重量为1.50kg。Z70净重为1.5千克。", "new", effective_from=date(2026, 1, 1),
                 supersedes="old")
    result = ask("比较2025年和2026年Z70的重量。", (old, new))
    assert result.verified
    assert {(c.effective_date.year, c.value) for c in result.claims} == {
        (2025, "1.4"), (2026, "1.50"), (2026, "1.5"),
    }


@pytest.mark.parametrize("other", ["别的装置", "烘干机", "Z91"])
def test_prohibition_must_apply_to_the_same_machine(other):
    question = "分选机异常时材料不全，可以继续运行吗？先如何处理？"
    action = "分选机异常须立即停止远程调试并通知值班员。"
    ban = "不得为补齐材料继续运行"
    refused(ask(question, action + ban + other + "。"))
    result = ask(question, action + ban + "分选机。")
    assert result.verified and result.answer.startswith(action) and ban + "分选机。" in result.answer


@pytest.mark.parametrize("text", [
    "分选机异常须立即停止远程调试并通知值班员，不得为补齐材料继续运行烘干机。",
    "烘干机异常须立即停止远程调试并通知值班员。不得为补齐材料继续运行烘干机。",
    "分选机异常须立即停止远程调试并通知值班员。烘干机不得为补齐材料继续运行。",
])
def test_action_and_ban_cannot_switch_the_requested_device(text):
    refused(ask("分选机异常时材料不全，可以继续运行吗？先如何处理？", text))


@pytest.mark.parametrize("extra", ["", "温度升高时立即停止并通知值班员。"])
def test_hazard_description_is_not_an_unbound_measurement(extra):
    text = f"分选机温度异常须立即停止远程调试并通知值班员。{extra}不得为补齐材料继续运行该设备。"
    result = ask("分选机异常时材料不全，可以继续运行吗？先如何处理？", text)
    assert result.verified and len(result.claims) == (3 if extra else 2)
    assert all(c.attribute != "工作温度" for c in result.claims)
