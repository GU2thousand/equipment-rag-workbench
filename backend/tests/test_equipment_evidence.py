from datetime import date

import pytest
from rag_app.core.answer import generate, verify_answer
from rag_app.core.models import Chunk, Document, Evidence, Options, Query
from rag_app.core.query import understand

TODAY = date(2026, 10, 1)
MANUAL = Document(
    document_id="display", document_family_id="exhibit", document_number="F", document_version="1",
    domain="equipment", title="展览动画控制说明", source_hash="e" * 64,
)
QUESTION = "遇到播放故障时如何处理？"
FIRST = "播放故障时，先停止演示动画"
NEXT = "随后确认图标变灰。"


def request(question, text, *, original=None):
    plan = understand(Query(question=question, domain="equipment"), (MANUAL,), Options())
    chunk = Chunk(chunk_id="sign", block_id="board", document=MANUAL, text=text,
                  original_text=text if original is None else original)
    return plan, (Evidence(citation_id="c1", text=text, chunk=chunk),), (MANUAL,)


def ask(text, question=QUESTION, **kwargs):
    return generate(*request(question, text, **kwargs), Options(), today=TODAY)


@pytest.mark.parametrize("separator", ["，", "；", "。", "！  "])
def test_procedure_keeps_actions_together_in_printed_order(separator):
    sequence = FIRST + separator + NEXT
    answer = ask("演示屏为灰色。" + sequence + "另见附件。")
    assert answer.status == "answered" and answer.verified
    assert answer.answer == sequence + " [c1]"
    assert [c.original_quote for c in answer.claims] == [sequence]


def test_model_bound_sequence_keeps_each_explicit_step_and_rejects_reordered_quote():
    sequence = "TW71 " + FIRST + "。然后，核对图标状态。接着复核播放列表。"
    evidence = request("TW71 " + QUESTION, sequence)
    answer = generate(*evidence, Options(), today=TODAY)
    assert answer.verified and answer.answer == sequence + " [c1]"
    claim, = answer.claims
    assert claim.object == "TW71" and claim.original_quote == sequence
    reordered = "TW71 " + FIRST + "。接着复核播放列表。然后，核对图标状态。"
    forged = claim.model_copy(update={"original_quote": reordered, "text": reordered, "value": reordered})
    answer = answer.model_copy(update={"claims": (forged,), "answer": reordered + " [c1]"})
    assert verify_answer(answer, *evidence, today=TODAY).status == "refused"


@pytest.mark.parametrize("tail", [
    "。", "，随后。", "。随后。", "。随后，画面为绿色。", "。\n" + NEXT,
    "。其他说明。" + NEXT, "。确认图标变灰。", "。随后确认另一型号 BX77 图标变灰。",
    "。随后确认配件状态。", "。随后确认图标变灰？",
])
def test_never_completes_an_action_from_unrelated_or_incomplete_text(tail):
    answer = ask(FIRST + tail)
    assert answer.reason_code == "UNCOVERED"
    assert not answer.claims and not answer.citations


@pytest.mark.parametrize("tail", ["。随后确认 TW71-B 图标变灰。", "。\n" + NEXT])
def test_never_inherits_a_model_across_a_subject_or_paragraph_change(tail):
    assert ask("TW71 " + FIRST + tail, "TW71 " + QUESTION).reason_code == "UNCOVERED"


def test_combined_quote_must_be_contiguous_in_the_original():
    answer = ask(FIRST + "。" + NEXT, original=FIRST + "。分页。" + NEXT)
    assert answer.reason_code == "UNCOVERED"


@pytest.mark.parametrize(("question", "definition"), [
    ("WBS 的含义是什么？", "WBS 指工作分解结构。"),
    ("WBS是什么意思？", "WBS 是指工作分解结构。"),
    ("WBS 指什么？", "WBS的定义为工作分解结构。"),
])
def test_acronym_definition_uses_the_named_entry_only(question, definition):
    answer = ask("SWBS 的含义是别的术语。" + definition + "WBS 可用于规划。", question)
    assert answer.verified and answer.answer == definition + " [c1]"
    assert [c.original_quote for c in answer.claims] == [definition]


@pytest.mark.parametrize("text", [
    "WB 的含义是工作簿。", "SWBS 指工作分解结构。", "WBS2 的含义是子项目。",
    "本页介绍 WBS 的含义。", "WBS 的含义待定。", "WBS 指示灯呈绿色。", "WBS 指令有效。",
    "WBS 指什么？", "WBS 是指。", "WBS 的含义是未知。",
])
def test_acronym_mention_prefix_or_generic_definition_word_does_not_suffice(text):
    answer = ask(text, "WBS 的含义是什么？")
    assert answer.reason_code == "UNCOVERED" and not answer.claims


def test_ambiguous_acronym_does_not_choose_or_conflate_two_expansions():
    answer = ask("WBS 指工作分解结构。WBS 指工作基准表。", "WBS 的含义是什么？")
    assert answer.reason_code == "UNCOVERED" and not answer.claims


@pytest.mark.parametrize("text", ["播放故障时先停止检查程序。", FIRST + "，随后资料过期。"])
def test_action_object_and_filing_nouns_are_not_steps(text):
    assert ask(text).reason_code == "UNCOVERED"


@pytest.mark.parametrize("tail", ["，随后隔离展区。", "。随后确认 TW71 图标变灰。"])
def test_valid_second_action_may_name_the_same_model(tail):
    sequence = "TW71 " + FIRST + tail
    answer = ask(sequence, "TW71 " + QUESTION)
    assert answer.verified and answer.answer == sequence + " [c1]"


def test_do_not_borrow_steps_after_an_explicit_subject_change_without_a_code():
    text = "TW71 " + FIRST + "。随后确认其他型号的图标变灰。"
    assert ask(text, "TW71 " + QUESTION).reason_code == "UNCOVERED"


def test_label_alone_cannot_supply_the_model_for_a_later_procedure():
    text = "TW71 展签。随后确认播放故障时先停止动画，再核对图标。"
    assert ask(text, "TW71 " + QUESTION).reason_code == "UNCOVERED"


@pytest.mark.parametrize("tail", ["。随后联系 BX77 值班员。", "。\n随后联系值班员。"])
def test_an_unbound_contact_in_the_same_chunk_cannot_complete_a_step(tail):
    assert ask(FIRST + tail).reason_code == "UNCOVERED"
