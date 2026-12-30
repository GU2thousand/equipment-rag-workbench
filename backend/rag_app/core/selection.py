"""Select complete, attributable evidence within both item and character budgets."""

import re
from collections import defaultdict
from itertools import pairwise
from unicodedata import normalize

from .dictionaries import EQUIPMENT_ACTIONS, EQUIPMENT_WARNINGS
from .models import Chunk, Evidence, Hit, Options, Plan, Query
from .query import tokenize

Facet = tuple[str, str]


def child_only(chunk: Chunk) -> Chunk:
    return chunk.model_copy(update={"parent_text": ""}) if chunk.parent_text else chunk


def in_scope(chunk: Chunk, query: Query) -> bool:
    doc, at = chunk.document, chunk.locator
    if doc.domain != query.domain or (query.document_ids and doc.document_id not in query.document_ids):
        return False
    if query.region and doc.region not in ("", "市级", query.region):
        return False
    if query.service_item and doc.service_item != query.service_item:
        return False
    if query.applicable_object and doc.applicable_object not in ("", "不限", query.applicable_object):
        return False
    if query.slide_number and query.slide_number != at.slide_number:
        return False
    return query.page_number is None or query.page_number == at.page_number


def _model_column(chunk: Chunk) -> str | None:
    for header, cell in zip(chunk.headers, chunk.cells, strict=False):
        if "型号" in header:
            return normalize("NFKC", cell).strip().casefold()
    return None


def facets(chunk: Chunk, plan: Plan, tokens: frozenset[str] | None = None) -> set[Facet]:
    """Derive requested attributes from printable evidence only."""
    result = set()
    doc_id = chunk.document.document_id
    if doc_id in plan.sources:
        result.add(("source", doc_id))
    if plan.query.compare_dates:
        result.add(("version", doc_id))
    if tokens is None:
        tokens = frozenset(tokenize(chunk.text, plan.query.domain))
    for term in plan.required:
        if term.casefold() in tokens or term in chunk.text:
            result.add(("attribute", f"{doc_id}/{term}" if plan.query.compare_dates else term))
    for row in plan.entities.get("row", ()):
        if row.casefold() in tokens:
            result.add(("row", row))
    if plan.models:
        bound = _model_column(chunk)
        subjects = tokens if bound is None else {bound}
        result.update(("model", m) for m in plan.models if m.casefold() in subjects)
    if plan.query.domain == "equipment" and "process" in plan.intents:
        result.update(("warning", word) for word in tokens.intersection(EQUIPMENT_WARNINGS))
        result.update(("action", word) for word in tokens.intersection(EQUIPMENT_ACTIONS))
    if "deadline" in plan.intents:
        if re.search(r"\d\s*个?\s*工作日", chunk.text):
            result.add(("rule", "duration"))
        if re.search(r"受理(?:当)?日.{0,8}(?:计入|起算|计作)", chunk.text):
            result.add(("rule", "start"))
    if "subsidy" in plan.intents:
        if re.search(r"\d\s*[%％]", chunk.text):
            result.add(("rule", "rate"))
        if re.search(r"(?:上限|最高|封顶).{0,12}\d\s*元", chunk.text):
            result.add(("rule", "cap"))
        if "四舍五入" in chunk.text:
            result.add(("rule", "rounding"))
    return result


def _wrong_model(chunk: Chunk, plan: Plan) -> bool:
    if not plan.models:
        return False
    targets = {m.casefold() for m in plan.models}
    bound = _model_column(chunk)
    if bound is not None:
        return bound not in targets
    tokens = set(tokenize(chunk.text, plan.query.domain))
    if targets & tokens:
        return False
    roots = {re.split(r"(?<=\d)[-.]", model)[0] for model in targets}
    return any(re.split(r"(?<=\d)[-.]", token)[0] in roots for token in tokens)


def selection_limits(hits: tuple[Hit, ...], options: Options) -> tuple[int, int]:
    """Keep the fixed baselines intact. A uniform score slope gives no cutoff signal."""
    if options.selection == "fixed":
        return options.final_k, options.final_k
    limit = min(6, options.final_k)
    scores = sorted(
        (h.rerank_score for h in hits if h.rerank_score is not None and h.rerank_score >= options.threshold),
        reverse=True,
    )[:limit + 1]
    gaps = [a - b for a, b in pairwise(scores)]
    if gaps and max(gaps) > sum(gaps) / len(gaps) + 1e-12:
        return limit, gaps.index(max(gaps)) + 1
    return limit, limit


def order_hits(
    hits: tuple[Hit, ...], plan: Plan, options: Options, labels: dict[str, set[Facet]],
) -> tuple[tuple[Hit, ...], int]:
    if options.selection not in {"priority", "coverage"}:
        return hits, 0
    remaining = list(range(len(hits)))
    groups = [labels[hit.chunk.chunk_id] for hit in hits]
    covered = set()
    chosen = []
    for _ in range(2):
        preferred = [
            i for i in remaining if hits[i].chunk.document.document_id in plan.sources
            or (not plan.sources and any(key == "model" for key, _ in groups[i]))
        ]
        if not preferred:
            break
        best = max(preferred, key=lambda i: (
            any(key == "model" for key, _ in groups[i]),
            len(groups[i] - covered) if options.selection == "coverage" else 0,
        ))
        chosen.append(best)
        covered.update(groups[best])
        remaining.remove(best)
    if options.selection == "coverage":
        while remaining:
            best = max(remaining, key=lambda i: len(groups[i] - covered))
            if not groups[best] - covered:
                break
            chosen.append(best)
            covered.update(groups[best])
            remaining.remove(best)
    return tuple(hits[i] for i in chosen + remaining), len(chosen)


def _reserve(
    later: tuple[Hit, ...], slots: int, labels: dict[str, set[Facet]], represented: set[Facet],
) -> int:
    chars = 0
    for hit in later:
        if slots == 0:
            break
        missing = labels[hit.chunk.chunk_id] - represented
        if missing:
            chars += len(hit.chunk.text)
            represented.update(missing)
            slots -= 1
    return chars


def select_context(
    hits: tuple[Hit, ...], plan: Plan, options: Options, *, chunks: tuple[Chunk, ...] = (),
) -> tuple[tuple[Evidence, ...], list[dict]]:
    limit, adaptive = selection_limits(hits, options)
    by_id = {c.chunk_id: c for c in chunks if in_scope(c, plan.query)}
    seen = set()
    rejected = set()
    eligible = []
    excluded = []
    for hit in hits:
        chunk = child_only(hit.chunk)
        key = chunk.chunk_id
        if (chunks and (key not in by_id or child_only(by_id[key]) != chunk)) or not in_scope(chunk, plan.query):
            continue
        if key in seen:
            excluded.append({"chunk_id": key, "reason": "duplicate_chunk"})
            continue
        seen.add(key)
        if hit.rerank_score is not None and hit.rerank_score < options.threshold:
            rejected.add(key)
            excluded.append({"chunk_id": key, "reason": "below_threshold"})
        elif options.selection != "fixed" and _wrong_model(chunk, plan):
            rejected.add(key)
            excluded.append({"chunk_id": key, "reason": "model_mismatch"})
        else:
            eligible.append(hit.model_copy(update={"chunk": chunk}) if hit.chunk is not chunk else hit)

    siblings = defaultdict(list)
    if options.strategy not in {"window", "row"}:
        parents = {(h.chunk.document, h.chunk.parent_id) for h in eligible if h.chunk.parent_id}
        for chunk in by_id.values():
            group = (chunk.document, chunk.parent_id)
            if group in parents and chunk.chunk_id not in rejected and not _wrong_model(chunk, plan):
                siblings[group].append(child_only(chunk))

    selected = []
    included = set()
    texts = {}
    available = options.max_chars
    labels = {}
    if options.selection in {"priority", "coverage"}:
        labels = {h.chunk.chunk_id: facets(h.chunk, plan) for h in eligible}
        for members in siblings.values():
            for member in members:
                if member.chunk_id not in labels:
                    labels[member.chunk_id] = facets(member, plan)
    ordered, protected = order_hits(tuple(eligible), plan, options, labels)
    covered = set()
    for i, hit in enumerate(ordered):
        chunk = hit.chunk
        text = chunk.text
        key = (chunk.document.document_id, re.sub(r"[\s，。：；]", "", normalize("NFKC", text)))
        if chunk.chunk_id in included:
            reason = "duplicate_parent"
        elif key in texts:
            reason = "duplicate_text" if texts[key] == text else "near_duplicate"
        elif len(selected) == limit:
            reason = "final_k"
        elif len(selected) >= adaptive and i >= protected:
            reason = "dynamic_k"
        elif len(text) > available:
            reason = "char_budget"
        else:
            reason = None
        if reason:
            excluded.append({"chunk_id": chunk.chunk_id, "reason": reason})
            continue
        members = ()
        family = siblings.get((chunk.document, chunk.parent_id), ())
        if len(family) > 1 and not included.intersection(c.chunk_id for c in family):
            parent = "\n".join(c.text for c in family)
            room = available
            if options.selection == "coverage":
                represented = covered.union(*(labels[c.chunk_id] for c in family))
                room -= _reserve(ordered[i + 1:], limit - len(selected) - 1, labels, represented)
            if len(parent) <= room:
                text, members = parent, tuple(family)
        for member in members or (chunk,):
            included.add(member.chunk_id)
            if options.selection == "coverage":
                covered.update(labels[member.chunk_id])
        texts[key] = chunk.text
        available -= len(text)
        selected.append(Evidence(
            citation_id=f"c{len(selected) + 1}", chunk=chunk, text=text, members=members,
        ))
    return tuple(selected), excluded
