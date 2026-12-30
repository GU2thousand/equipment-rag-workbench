"""Select complete, attributable evidence within both item and character budgets."""

import re
from collections import defaultdict
from collections.abc import Iterator
from itertools import pairwise
from typing import NamedTuple
from unicodedata import normalize

from .chunking import row_labels
from .dictionaries import EQUIPMENT_ACTIONS, EQUIPMENT_WARNINGS, ROWS, aliases
from .models import Chunk, Document, Evidence, Hit, Options, Plan, Query
from .procedures import missing_records, prohibits_running_for_records
from .query import tokenize
from .tables import FOOTNOTE

_ROW_NAMES = aliases(ROWS)


class Facet(NamedTuple):
    kind: str
    value: str
    scope: tuple[str, ...] = ()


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
    for header, cell in zip(row_labels(chunk), chunk.cells, strict=False):
        if "型号" in header:
            return normalize("NFKC", cell).strip().casefold()
    return None


def _table_header(chunk: Chunk) -> bool:
    return bool(chunk.locator.table_id and chunk.headers and not chunk.cells)


def facets(chunk: Chunk, plan: Plan, tokens: frozenset[str] | None = None) -> set[Facet]:
    """Derive requested attributes from printable evidence only."""
    result = set()
    doc_id = chunk.document.document_id
    if doc_id in plan.sources:
        result.add(Facet("source", doc_id))
    if plan.query.compare_dates:
        result.add(Facet("version", doc_id))
    if _table_header(chunk):
        return result
    if tokens is None:
        tokens = frozenset(tokenize(chunk.text, plan.query.domain))
    scope = (doc_id,) if plan.query.compare_dates else tuple(
        getattr(chunk.document, key) for key in ("region", "service_item", "applicable_object")
        if len(plan.entities.get(key, ())) > 1
    )
    requested = plan.entities.get("row", ())
    if requested and chunk.cells:
        subject = chunk.cells[0].strip()
        row = _ROW_NAMES.get(subject, subject)
        if row not in requested:
            return result
        rows = (row,)
        result.add(Facet("table_row", row, scope))
    else:
        rows = tuple(row for row in requested if row.casefold() in tokens)
    result.update(Facet("row", row, scope) for row in rows)
    terms = plan.required
    if not terms and plan.query.domain == "civic" and "condition" in plan.intents:
        terms = ("例外",)
    for term in terms:
        if term == "例外":
            if any(
                str(getattr(chunk.locator, field)) not in values
                for field in ("page_number", "slide_number")
                if (values := plan.entities.get("exception_" + field))
            ):
                continue
            if not chunk.cells and FOOTNOTE.match(chunk.text):
                result.add(Facet("footnote", term, scope))
        if term.casefold() in tokens or term in chunk.text:
            result.add(Facet("attribute", term, scope))
    if plan.models:
        bound = _model_column(chunk)
        subjects = tokens if bound is None else {bound}
        result.update(Facet("model", m, scope) for m in plan.models if m.casefold() in subjects)
    if plan.query.domain == "equipment" and "process" in plan.intents:
        if missing_records(plan.query.question) and prohibits_running_for_records(chunk.original_text or chunk.text):
            result.add(Facet("prohibition", "operation", scope))
        result.update(Facet("warning", word, scope) for word in tokens.intersection(EQUIPMENT_WARNINGS))
        result.update(Facet("action", word, scope) for word in tokens.intersection(EQUIPMENT_ACTIONS))
    if "deadline" in plan.intents:
        if re.search(r"\d\s*个?\s*工作日", chunk.text):
            result.add(Facet("rule", "duration", scope))
        if re.search(r"受理(?:当)?日.{0,8}(?:计入|起算|计作)", chunk.text):
            result.add(Facet("rule", "start", scope))
    if "subsidy" in plan.intents or plan.required == ("补贴",):
        if re.search(r"\d\s*[%％]", chunk.text):
            result.add(Facet("rule", "rate", scope))
        if re.search(r"(?:上限|最高|封顶).{0,12}\d\s*元", chunk.text):
            result.add(Facet("rule", "cap", scope))
        if "四舍五入" in chunk.text:
            result.add(Facet("rule", "rounding", scope))
    return result


def _wrong_model(chunk: Chunk, plan: Plan) -> bool:
    if not plan.models or _table_header(chunk):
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
    named = {i for i, hit in enumerate(hits) if hit.chunk.document.document_id in plan.sources}
    if named and options.selection == "coverage":
        named_facets = {facet for i in named for facet in groups[i]}
        groups = [group if i in named else group - named_facets for i, group in enumerate(groups)]
    covered = set()
    chosen = []

    def coverage(i: int) -> tuple[bool, int]:
        missing = groups[i] - covered
        return any(f.kind == "prohibition" for f in missing), len(missing)

    for _ in range(2):
        preferred = [
            i for i in remaining if i in named
            or (not plan.sources and any(f.kind == "model" for f in groups[i]))
        ]
        if not preferred:
            break
        best = max(preferred, key=lambda i: (
            any(f.kind == "model" for f in groups[i]),
            coverage(i) if options.selection == "coverage" else (False, 0),
        ))
        chosen.append(best)
        covered.update(groups[best])
        remaining.remove(best)
    if options.selection == "coverage":
        while remaining:
            best = max(remaining, key=coverage)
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


def _parent_key(chunk: Chunk) -> tuple[Document, str | None, str | None]:
    return chunk.document, chunk.parent_id, chunk.locator.table_id


def compact_table(members: tuple[Chunk, ...]) -> str | None:
    """Print shared headers and notes once when the originals account for every child."""
    headers = [c for c in members if _table_header(c)]
    rows = [c for c in members if c.cells]
    if len(headers) > 1 or not rows:
        return None
    source = headers[0] if headers else rows[0]
    at = source.locator
    heading = " | ".join(source.headers)
    if not source.parent_id or not at.table_id or not heading:
        return None
    if headers and source.text != heading:
        return None
    if not headers and at.page_range and at.page_range != (at.page_number, at.page_number):
        return None
    for member in members:
        loc = member.locator
        if (not member.original_text or _parent_key(member) != _parent_key(source)
                or loc.sheet_name != at.sheet_name or loc.slide_number != at.slide_number
                or loc.page_range != at.page_range or member.table_title != source.table_title):
            return None
        if not headers and (loc.page_number != at.page_number or member.char_range != (0, len(member.original_text))):
            return None
        if not member.cells and member.text != member.original_text:
            return None
    notes = tuple(c.text for c in members if not c.headers and not c.cells)
    for row in rows:
        if (row.headers != source.headers or row.units != source.units or row.footnotes != notes
                or (not headers and row.printed_header != heading)
                or len(row.cells) != len(source.headers) or row.original_text != " | ".join(row.cells)
                or row.text != "\n".join((heading, row.original_text, *notes))):
            return None
    title = (source.table_title,) if not headers and source.table_title else ()
    return "\n".join((*title, heading, *(row.original_text for row in rows), *notes))


def _expansions(chunk: Chunk, family: list[Chunk], options: Options) -> Iterator[tuple[Chunk, ...]]:
    yield tuple(family)
    if options.selection == "coverage" and chunk.cells and chunk.locator.table_id:
        origins = tuple(
            c for c in family if c == chunk or _table_header(c) or (not c.cells and c.text in chunk.footnotes)
        )
        if 1 < len(origins) < len(family):
            yield origins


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
        parents = {_parent_key(h.chunk) for h in eligible if h.chunk.parent_id}
        for chunk in by_id.values():
            group = _parent_key(chunk)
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
        family = siblings.get(_parent_key(chunk), ())
        if len(family) > 1 and chunk in family and not included.intersection(c.chunk_id for c in family):
            for expansion in _expansions(chunk, family, options):
                parent = "\n".join(c.text for c in expansion)
                room = available
                if options.selection == "coverage":
                    represented = covered.union(*(labels[c.chunk_id] for c in expansion))
                    room -= _reserve(ordered[i + 1:], limit - len(selected) - 1, labels, represented)
                if len(parent) > room or (chunk.locator.table_id and not any(_table_header(c) for c in expansion)):
                    compact = compact_table(expansion)
                    if compact is not None and len(compact) <= room:
                        parent = compact
                if len(parent) <= room:
                    text, members = parent, expansion
                    break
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
