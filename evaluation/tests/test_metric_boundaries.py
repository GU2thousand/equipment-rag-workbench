import pytest
from rag_app.core.models import (
    Answer,
    Chunk,
    Claim,
    Document,
    Evidence,
    Plan,
    Query,
    Result,
    Retrieval,
)

from evaluation.civic_scoring import score


@pytest.mark.parametrize(
    ("compute", "reported", "expected"),
    [(False, None, True), (True, None, False), (True, "80.00", False), (True, "90.00", True)],
)
def test_subsidy_cap_is_not_the_calculated_payment(compute, reported, expected):
    question = "核定费用1000元，实际补贴多少？" if compute else "补贴上限多少？"
    policy = "补贴按核定费用的10%计算，最高90元，按四舍五入保留两位小数。"
    doc = Document(
        document_id="shed-v1",
        document_family_id="shed",
        document_number="棚〔2025〕7号",
        document_version="v1",
        title="合成雨棚补贴",
        source_hash="e" * 64,
    )
    row = Chunk(document=doc, block_id="rule", chunk_id="rule", text=policy)
    case = {
        "case_id": "synthetic-cap",
        "question": question,
        "expected_behavior": "answered",
        "reason_code": "OK",
        "task_type": "subsidy" if compute else "single",
        "tags": ["subsidy", "calculation"] if compute else ["single"],
        "gold_answer_points": ["90元"],
        "required_evidence_groups": [{"any_of": [{"document_id": doc.document_id, "quote": policy}]}],
        "allowed_sources": [doc.document_id],
        "forbidden_sources": [],
    }
    source = {
        "citation_id": "c1",
        "document_id": doc.document_id,
        "document_version": doc.document_version,
        "chunk_id": row.chunk_id,
        "original_quote": policy,
    }
    base = Claim(**source, claim_id="basis", document_number=doc.document_number, text=policy)
    claims, calculations = [base], []
    if reported:
        claims.append(
            Claim(
                **source,
                document_number=doc.document_number,
                claim_id="calc-basis",
                support="calculation",
                text=f"补贴金额为{reported}元。",
                value=reported,
                unit="元",
                attribute="补贴金额",
            )
        )
        calculations.append(
            {
                **source,
                "op": "subsidy",
                "rule_claim_id": "basis",
                "input_source": "question",
                "inputs": {"amount": "1000", "percent": "10", "cap": "90", "unit": "元", "base": "核定费用"},
                "steps": [
                    {"op": "div", "result": "0.1"},
                    {"op": "mul", "result": "100"},
                    {"op": "min", "result": "90"},
                    {"op": "round_half_up", "digits": 2, "result": reported},
                ],
                "result": reported,
                "unit": "元",
            }
        )
    result = Result(
        request_id="q",
        run_id="r",
        trace_id="t",
        plan=Plan(query=Query(question=question), normalized=question, variants=(question,)),
        retrieval=Retrieval(context=(Evidence(citation_id="c1", chunk=row, text=policy),)),
        answer=Answer(
            status="answered",
            reason_code="OK",
            answer="\n".join(f"{claim.text} [c1]" for claim in claims),
            citations=("c1",),
            claims=tuple(claims),
            calculations=tuple(calculations),
        ),
    )
    scored = score(case, result)
    assert scored["correct"] is expected
    assert scored["checks"]["facts"] == [expected]
    assert scored["metrics"]["answer_accuracy"]["numerator"] == int(expected)


@pytest.mark.parametrize(
    ("field", "labels"), [("region", ("西区", "东区")), ("applicable_object", ("个人", "企业"))]
)
@pytest.mark.parametrize("support", ["table", "extractive"])
@pytest.mark.parametrize("swapped", [False, True])
def test_comparison_labels_must_match_source_metadata(field, labels, support, swapped):
    question = f"{labels[0]}与{labels[1]}续办的办理时限分别是多少？"
    points, groups, ids, evidence, claims = [], [], [], [], []
    for i, label in enumerate(labels):
        doc = Document(
            document_id=f"shed-{i}",
            document_family_id=f"shed-{i}",
            document_number=f"棚〔2025〕{8 + i}号",
            document_version="v1",
            title=f"{label}雨棚续办",
            source_hash=str(i) * 64,
            **{field: label},
        )
        value = str(4 + i)
        text = f"续办的办理时限为{value}工作日。"
        table = support == "table"
        quote = f"项目 | 办理时限（工作日）\n续办 | {value}" if table else text
        row = Chunk(
            document=doc,
            block_id="rule",
            chunk_id=f"chunk-{i}",
            text=quote,
            headers=("项目", "办理时限（工作日）") if table else (),
            units=("", "工作日") if table else (),
            cells=("续办", value) if table else (),
        )
        points.append(f"{value}个工作日")
        ids.append(doc.document_id)
        groups.append({"any_of": [{"document_id": doc.document_id, "quote": quote}]})
        evidence.append(Evidence(citation_id=f"c{i}", chunk=row, text=quote))
        claims.append(
            Claim(
                claim_id=f"term-{i}",
                citation_id=f"c{i}",
                document_id=doc.document_id,
                document_number=doc.document_number,
                document_version=doc.document_version,
                chunk_id=row.chunk_id,
                original_quote=quote,
                attribute="办理时限",
                object="续办",
                value=value,
                unit="工作日",
                support=support,
                text=f"{labels[1 - i] if swapped else label}，{text}",
            )
        )
    case = {
        "case_id": "synthetic-compare",
        "question": question,
        "expected_behavior": "answered",
        "reason_code": "OK",
        "task_type": "comparison",
        "gold_answer_points": points,
        "required_evidence_groups": groups,
        "allowed_sources": ids,
        "forbidden_sources": [],
    }
    result = Result(
        request_id="q",
        run_id="r",
        trace_id="t",
        plan=Plan(
            query=Query(question=question),
            normalized=question,
            variants=(question,),
            entities={field: labels},
        ),
        retrieval=Retrieval(context=tuple(evidence)),
        answer=Answer(
            status="answered",
            reason_code="OK",
            answer="\n".join(f"{claim.text} [{claim.citation_id}]" for claim in claims),
            citations=tuple(claim.citation_id for claim in claims),
            claims=tuple(claims),
        ),
    )
    scored = score(case, result)
    assert scored["checks"]["supported"] == (0 if swapped else 2)
    assert scored["correct"] is not swapped
