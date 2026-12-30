import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from rag_app.core.models import Document

from .corpus_questions import Anchor, Case


def _evidence(anchor: Anchor, document: Document) -> dict:
    item = {"document_id": document.document_id, "quote": anchor.quote}
    extension = Path(document.filename).suffix
    if extension in (".pdf", ".pptx"):
        if not anchor.leaves:
            raise ValueError(f"missing page or slide for {anchor.document_id}")
        key = "page_number" if extension == ".pdf" else "slide_number"
        return {"any_of": [{**item, key: leaf} for leaf in anchor.leaves]}
    if anchor.leaves:
        raise ValueError(f"unexpected page or slide for {anchor.document_id}")
    if extension == ".xlsx":
        item["sheet_name"] = "受理清单"
    return {"any_of": [item]}


def _difficulty(spec: Case) -> str:
    if len(spec.anchors) > 1 or "calculation" in spec.tags or spec.task == "conflict":
        return "hard"
    if spec.task in ("single", "condition", "process") or (
        spec.task == "table" and not spec.tags
    ):
        return "easy"
    return "medium"


def _errors(spec: Case) -> list[str]:
    if spec.reason != "OK":
        return ["输出无依据结论", "将系统失败作为有效响应", "混淆拒答和澄清原因"]
    errors = ["使用错误地区、对象或失效版本", "漏引或错引原文"]
    if "calculation" in spec.tags:
        errors.append("代入错误规则、金额或日历")
    if spec.task == "exception" or "footnote" in spec.tags:
        errors.append("忽略例外或反转否定关系")
    if len(spec.anchors) > 1:
        errors.append("遗漏必要证据或混淆各项对应关系")
    return errors


def _partitions(split: str | None):
    if split not in (None, "dev", "test"):
        raise ValueError("split must be dev or test")
    if split in (None, "dev"):
        from .corpus_development import DEV

        yield "dev", DEV
    if split in (None, "test"):
        from .corpus_heldout import TEST

        yield "test", TEST


def build_cases(
    documents: tuple[Document, ...], *, split: str | None = None
) -> list[dict]:
    by_id = {doc.document_id: doc for doc in documents}
    if len(by_id) != len(documents):
        raise ValueError("duplicate document ID")
    sources = defaultdict(set)
    for doc in documents:
        sources[doc.service_item].add(doc.document_id)
    cases = []
    for partition, specs in _partitions(split):
        for i, spec in enumerate(specs, 1):
            policy = by_id[spec.source]
            allowed = {anchor.document_id for anchor in spec.anchors}
            if not allowed.issubset(sources[policy.service_item]):
                raise ValueError("cross-family evidence")
            behavior = "answered"
            if spec.reason != "OK":
                behavior = (
                    "clarify" if spec.reason.startswith("MISSING_") else "refused"
                )
            cases.append(
                {
                    "case_id": f"CIV-{partition.upper()}-{i:03}",
                    "question": spec.question,
                    "split": partition,
                    "policy_family": policy.service_item,
                    "service_item": policy.service_item,
                    "region": policy.region if spec.region is None else spec.region,
                    "applicable_object": policy.applicable_object
                    if spec.applicant is None
                    else spec.applicant,
                    "effective_date": spec.at,
                    "task_type": spec.task,
                    "tags": [spec.task, *spec.tags],
                    "difficulty": _difficulty(spec),
                    "expected_behavior": behavior,
                    "reason_code": spec.reason,
                    "gold_answer_points": list(spec.points),
                    "required_evidence_groups": [
                        _evidence(a, by_id[a.document_id]) for a in spec.anchors
                    ],
                    "allowed_sources": sorted(allowed),
                    "forbidden_sources": sorted(sources[policy.service_item] - allowed),
                    "critical_errors": _errors(spec),
                    "scoring_method": "fact_and_evidence"
                    if allowed
                    else "behavior_and_reason",
                    "annotation_status": "generated_unreviewed",
                    "generation_method": "ai_authored_synthetic",
                }
            )
    return cases


def _digest(records: list[dict], key: str) -> str:
    data = json.dumps(
        sorted(records, key=lambda r: r[key]),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return sha256(data.encode()).hexdigest()


def freeze_hashes(documents: tuple[Document, ...], cases: list[dict]) -> dict[str, str]:
    return {
        "corpus": _digest(
            [doc.model_dump(mode="json") for doc in documents], "document_id"
        ),
        "dev": _digest([case for case in cases if case["split"] == "dev"], "case_id"),
        "test": _digest([case for case in cases if case["split"] == "test"], "case_id"),
        "all": _digest(cases, "case_id"),
    }


FROZEN_HASHES = {
    "corpus": "3a12b2c6b81af83ec02638337467c2a24afea9db727532b6f8b1a8f57d88cf9b",
    "dev": "6b4f9bcbd1bbf90ce2a2a6dd0519dcfc68f5751790fb2403501c8b09b1e6dfa8",
    "test": "b061c7eeda4308a3deb748de4a2cd9c85fc936d9c8390a919d2dea2af17ec687",
    "all": "33c742eccdbbee74a96c2e42f52b37189cb17da70c75e807f57f9f57b5d3fc2c",
}
