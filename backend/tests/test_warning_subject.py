from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.models import Document, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench

QUESTION = "升降机异常报警时材料不齐，能继续运行吗？先如何处理？"
ACTION = "升降机异常应立即停止远程测试并联系值班员。"
BAN = "严禁为了补齐记录继续运行。"


def ask(warning, *, question=QUESTION, action=ACTION):
    data = (action + warning).encode()
    doc = Document(
        document_id="guide", document_family_id="guide", document_version="1", document_number="01",
        title="值班操作规程", domain="equipment", filename="guide.md", source_hash=sha256(data).hexdigest(),
    )
    bench = Workbench((parse_document(doc, data),), today=date(2026, 8, 1))
    result = bench.ask(Query(question=question, domain="equipment"))
    assert action + warning in "".join(e.text for e in result.retrieval.context)
    return result.answer


def rejected(answer):
    assert answer.status == "refused" and answer.reason_code == "UNCOVERED"
    assert not (answer.verified or answer.claims or answer.citations or answer.calculations)


def supported(answer, warning):
    assert answer.status == "answered" and answer.verified
    assert [c.original_quote for c in answer.claims] == [ACTION, warning]
    assert set(answer.citations) == {c.citation_id for c in answer.claims}
    assert answer.answer.startswith(ACTION) and warning in answer.answer


@pytest.mark.parametrize("condition", [
    "{}报警时", "当{}发出警报时，", "若{}出现告警后，", "{}报警解除前",
    "在{}运行期间，", "{}开机前", "{}停机后，记录缺失时，",
    "记录不齐时，{}处于停机状态下，", "{}的记录缺失时", "{}温度升高时，", "{}结霜时，",
    "启动{}前，", "关闭{}后", "使用{}时", "若{}已经启动，", "如{}再次报警时，",
])
def test_warning_condition_is_scoped_to_the_device(condition):
    warning = condition + BAN
    rejected(ask(warning.format("冷却泵")))
    matching = warning.format("升降机")
    supported(ask(matching), matching)


@pytest.mark.parametrize("condition", [
    "该设备报警时", "机器发出警报后，", "发生告警时，", "记录缺失时", "材料不齐时，",
    "在此情况下，", "报警解除前", "恢复运行前，", "停机后", "尚未补齐记录前，", "确认安全后，",
    "复核完成前，", "听到报警后，", "再次报警后，", "重新启动前", "未解除警报前，",
    "未确认安全前，", "运行日志不全时，", "现场出现告警后，", "如有报警时，", "突然报警时",
    "还在报警时，", "尚未恢复正常运行前", "长时间停机后，",
])
def test_unnamed_conditions_do_not_change_device(condition):
    warning = condition + BAN
    supported(ask(warning), warning)


def test_alarm_alone_still_requires_a_matching_prohibition():
    question = "升降机报警时记录缺失，能否继续运行？先如何处理？"
    warning = "升降机报警时" + BAN
    supported(ask(warning, question=question), warning)
    rejected(ask("排风扇报警时" + BAN, question=question))


def test_alarm_with_an_adverb_preserves_an_unfamiliar_device_name():
    rejected(ask("反应釜突然报警时，" + BAN))
    warning = "升降机突然报警时，" + BAN
    supported(ask(warning), warning)


def test_device_mentioned_in_follow_up_is_not_the_subject_of_the_stop():
    action = "升降机异常应立即停止远程测试并联系冷却泵值班员。"
    rejected(ask("冷却泵异常时" + BAN, action=action))


def test_generic_condition_cannot_override_an_explicit_run_target():
    rejected(ask("记录不全时，不得为补齐记录继续运行排风扇。"))


@pytest.mark.parametrize("warning", [
    "不可删除录像，允许重启升降机。",
    "不得清空记录，但可以继续运行。",
    "不要为补录录像而暂停，仍可运行。",
    "严禁补录期间关闭录像，重启须报备。",
    "禁止删除截图后重启升降机。",
    "不可忘记录像并继续运转。",
    "不可为补齐记录停止运行。",
    "不得为录像中断运行。",
    "禁止为收集证据而停止操作。",
    "不得为补录记录，允许用户继续开机。",
])
def test_ban_must_govern_the_run_action(warning):
    rejected(ask(warning))


@pytest.mark.parametrize("warning", [
    "不可为补录录像而重启升降机。",
    "不得为了收集报修记录，要求操作员在异常时继续运行。",
    "禁止为了拍照，反复启动升降机。",
    "不要为取证重新开机。",
])
def test_record_collection_is_the_purpose_of_the_prohibited_run(warning):
    supported(ask(warning), warning)
