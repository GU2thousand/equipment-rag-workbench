"""Original examples for source selection, policy changes and incomplete procedures."""

from datetime import date
from hashlib import sha256
from io import BytesIO

import pytest
from openpyxl import Workbook
from rag_app.core.answer import verify_answer
from rag_app.core.chunking import chunks
from rag_app.core.models import Document, Hit, Options, Query
from rag_app.core.parsing import parse_document
from rag_app.core.pipeline import Workbench
from rag_app.core.query import understand
from rag_app.core.retrieval import select_context
from rag_app.hybrid import reciprocal_rank_fusion

TODAY = date(2024, 7, 20)
LIMITS = Options(top_k=10, final_k=5, max_chars=6000)


def source(key, title, data, **fields):
    extension = "xlsx" if isinstance(data, bytes) else "md"
    raw = data if isinstance(data, bytes) else data.encode()
    document = Document(
        document_id=key,
        document_family_id=fields.pop("document_family_id", key),
        document_number=key,
        document_version=fields.pop("document_version", "1"),
        domain=fields.pop("domain", "equipment"),
        filename=f"{title}.{extension}",
        title=title,
        source_hash=sha256(raw).hexdigest(),
        **fields,
    )
    return parse_document(document, raw)


def ask(sources, question):
    desk = Workbench(sources, options=LIMITS, today=TODAY)
    return desk.ask(Query(question=question, domain=sources[0].document.domain))


def workbook(key, title, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "测距仪"
    sheet.append(("型号", "噪声 dB(A)", "重量 kg", "接口"))
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    book.save(output)
    return source(key, title, output.getvalue(), aliases=("测距速查",))


LOOKUP = "查《北仓测距仪选型表》里 L71 的重量、接口和噪声。"


@pytest.fixture
def books():
    other = workbook(
        "trial",
        "样机选型表",
        [
            ("L71", 43, 3.6, "BNC"),
            ("L70", 42, 2.5, "M10"),
            ("L72", 46, 2.8, "DIN"),
            ("L71-Lite", 60, 4.1, "USB"),
            ("L73", 47, 3.3, "M8"),
        ],
    )
    main = workbook(
        "stock",
        "北仓测距仪选型表",
        [("L71-Lite", 58, 3.5, "RJ45"), ("L71", 41, 2.7, "M14")],
    )
    return other, main


def test_sixth_result_survives_the_five_item_budget(books):
    others, requested = books
    rows = (*chunks(others), chunks(requested)[-1])
    pool = [{"chunk_id": row.chunk_id, "score": 1} for row in rows]
    fused = reciprocal_rank_fusion(
        [pool[i] for i in (0, 5, 1, 2, 3)],
        [pool[i] for i in (4, 0, 1, 2, 3)],
        LIMITS.top_k,
    )
    assert fused[5]["chunk_id"] == rows[5].chunk_id
    by_id = {row.chunk_id: row for row in rows}
    hits = tuple(
        Hit(chunk=by_id[h["chunk_id"]], score=h["score"], lanes=h["lanes"])
        for h in fused
    )
    plan = understand(
        Query(question=LOOKUP, domain="equipment"),
        tuple(b.document for b in books),
        LIMITS,
    )
    selected, _ = select_context(hits, plan, LIMITS, chunks=rows)
    assert len(selected) <= 5 and sum(len(e.text) for e in selected) <= 6000
    assert any(
        e.chunk.chunk_id == rows[5].chunk_id and rows[5].text in e.text
        for e in selected
    )


def test_exact_model_cites_all_three_columns_from_requested_workbook(books):
    result = ask(books, LOOKUP)
    answer = result.answer
    assert answer.status == "answered" and answer.verified
    assert {(c.attribute, c.value, c.unit) for c in answer.claims} == {
        ("重量", "2.7", "kg"),
        ("噪声", "41", "dB(A)"),
        ("接口", "M14", ""),
    }
    for claim in answer.claims:
        assert claim.document_id == "stock" and claim.object == "L71"
        assert (
            claim.locator.sheet_name == "测距仪" and claim.locator.cell_range == "A3:D3"
        )
        assert claim.original_quote and claim.original_quote in next(
            e.text
            for e in result.retrieval.context
            if e.citation_id == claim.citation_id
        )
        assert claim.value + claim.unit in answer.answer.replace(" ", "")
        assert f"[{claim.citation_id}]" in answer.answer
    assert "L71-Lite" not in answer.answer and "BNC" not in answer.answer


def test_model_suffix_casing_does_not_hide_the_matching_row(books):
    answer = ask(books, "查《北仓测距仪选型表》里 L71-LITE 的接口。").answer
    assert answer.status == "answered" and "RJ45" in answer.answer
    assert {claim.locator.cell_range for claim in answer.claims} == {"A2:D2"}


def test_shared_alias_does_not_pick_a_workbook_arbitrarily(books):
    answer = ask(books, "查《测距速查》里 L71 的重量。").answer
    assert answer.status == "clarify" and not answer.claims


@pytest.fixture
def notices():
    fields = {
        "domain": "civic",
        "service_item": "集市摊位续证",
        "document_family_id": "market",
    }
    old = source(
        "spring",
        "集市摊位续证旧规",
        "续证费用为16元。\n办理时限为7个工作日。",
        effective_from=date(2023, 1, 1),
        effective_to=date(2023, 12, 31),
        status="DEPRECATED",
        **fields,
    )
    new = source(
        "summer",
        "集市摊位续证新规",
        "续证费用为16元。\n办理时限为4个工作日。",
        effective_from=date(2024, 1, 1),
        supersedes="spring",
        document_version="2",
        **fields,
    )
    return old, new


def test_same_fee_does_not_authorize_previous_version(notices):
    current = ask(notices, "2024年1月1日集市摊位续证费用是多少？")
    past = ask(notices, "2023-12-31集市摊位续证费用是多少？")
    for result, key in ((past, "spring"), (current, "summer")):
        assert result.answer.status == "answered" and "16元" in result.answer.answer
        assert {c.document_id for c in result.answer.claims} == {key}
        assert {h.chunk.document.document_id for h in result.retrieval.candidates} == {
            key
        }
        for lane in ("dense", "bm25"):
            assert {h["document_id"] for h in result.retrieval.trace[lane]} == {key}
    stale = past.answer.model_copy(
        update={
            "claims": tuple(
                c.model_copy(update={"effective_date": date(2024, 1, 1)})
                for c in past.answer.claims
            ),
        }
    )
    checked = verify_answer(
        stale,
        current.plan,
        past.retrieval.context,
        tuple(p.document for p in notices),
        today=TODAY,
    )
    assert checked.status == "refused" and not checked.claims


def test_cross_year_answer_pairs_each_term_with_its_source(notices):
    result = ask(notices, "比较2023年和2024年集市摊位续证的费用与办理时限。")
    assert result.answer.status == "answered" and result.answer.verified
    assert {
        (c.document_id, c.effective_date.year, c.value) for c in result.answer.claims
    } == {
        ("spring", 2023, "16"),
        ("spring", 2023, "7"),
        ("summer", 2024, "16"),
        ("summer", 2024, "4"),
    }
    for c in result.answer.claims:
        assert str(c.effective_date.year) in c.text and c.text in result.answer.answer
        assert f"[{c.citation_id}]" in result.answer.answer


ALERT = "模拟舱发生信号异常，先停止远程测试并通知值班工程师。"
BAN = "不得为补录波形而继续运行模拟舱。"
RECORDS = "报修材料应附资产编号及当天的波形记录。"
QUESTION = (
    "根据《模拟舱报修手册》，信号异常时波形材料还没录完，能继续运行吗？谁先处理？"
)


def manuals(*rules):
    other = source("lab", "旧展台登记须知", "信号异常处理记录先交给前台复印。")
    manual = source(
        "booth",
        "模拟舱报修手册",
        "\n".join(
            (
                "# 材料归档",
                RECORDS,
                "# 测试限制",
                *rules,
                "# 附录",
                "补件窗口在展厅西门。",
            )
        ),
    )
    return other, manual


def test_incident_requires_both_action_and_prohibition():
    result = ask(manuals(BAN, "## 异常处理", ALERT), QUESTION)
    answer = result.answer
    assert answer.status == "answered" and answer.verified
    assert {c.document_id for c in answer.claims} == {"booth"}
    for line, index in ((ALERT, 5), (BAN, 3)):
        claim = next(c for c in answer.claims if c.original_quote == line)
        assert claim.locator.paragraph_index == index
        assert line in answer.answer and f"[{claim.citation_id}]" in answer.answer
    assert RECORDS not in answer.answer or answer.answer.index(
        ALERT
    ) < answer.answer.index(RECORDS)


@pytest.mark.parametrize("rules", [(), (ALERT,), (BAN,)])
def test_incomplete_incident_procedure_is_withheld(rules):
    answer = ask(manuals(*rules), QUESTION).answer
    assert answer.status == "refused" and not answer.claims


def test_ordinary_filing_question_does_not_trigger_incident_procedure():
    answer = ask(
        manuals(BAN, ALERT), "根据《模拟舱报修手册》，报修需要准备什么材料？"
    ).answer
    assert answer.status == "answered" and RECORDS in answer.answer
    assert ALERT not in answer.answer and BAN not in answer.answer


@pytest.fixture
def warranties():
    conditions = {"document_family_id": "camera", "service_item": "相机售后政策"}
    first = source(
        "iris-a",
        "相机售后政策初版",
        "主机基本保修为9个月。\n保修起算以交付日期为准。\n另购镜头配件保修11个月。",
        effective_from=date(2023, 1, 1),
        effective_to=date(2023, 12, 31),
        status="DEPRECATED",
        **conditions,
    )
    revised = source(
        "iris-b",
        "相机售后政策修订版",
        "主机基本保修为20个月。\n保修起算以交付日期为准。\n"
        "另购镜头配件标准期限为11个月，不享受整机注册延保。\n"
        "错误示例：另购镜头配件保修30个月，错在套用了整机规则。",
        effective_from=date(2024, 1, 1),
        supersedes="iris-a",
        document_version="2",
        **conditions,
    )
    return first, revised


def test_component_warranty_excludes_main_unit_and_counterexample(warranties):
    answer = ask(
        warranties,
        "按2024年相机售后政策，另购镜头配件保修多久，可以享受整机注册延保吗？",
    ).answer
    assert answer.status == "answered" and answer.verified
    assert "11个月" in answer.answer and "不享受整机注册延保" in answer.answer
    assert "20个月" not in answer.answer and "30个月" not in answer.answer
    assert {c.document_id for c in answer.claims} == {"iris-b"}


def test_both_whole_unit_terms_and_start_conditions_are_cited(warranties):
    answer = ask(
        warranties, "比较2023年和2024年相机售后政策的整机保修月数和起算点。"
    ).answer
    assert answer.status == "answered" and answer.verified
    assert "11个月" not in answer.answer and "30个月" not in answer.answer
    for document, term in (("iris-a", "9个月"), ("iris-b", "20个月")):
        quotes = [c.original_quote for c in answer.claims if c.document_id == document]
        assert any(term in quote for quote in quotes)
        assert any("交付日期" in quote for quote in quotes)
        assert term in answer.answer


@pytest.mark.parametrize(
    "unrelated",
    ["运行日志不应顶替报修凭证。", "本资料仅用于软件展示，不可用于实物操作。"],
)
def test_unrelated_prohibition_does_not_authorize_incident_advice(unrelated):
    answer = ask(manuals(ALERT, unrelated), QUESTION).answer
    assert answer.status == "refused" and not answer.claims
