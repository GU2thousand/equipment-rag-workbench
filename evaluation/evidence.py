"""Map versioned gold evidence to an offline chunk catalog without retrieving answers."""

import argparse
import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal, Self

from openpyxl.utils.cell import range_boundaries
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    ValidationError,
    model_validator,
)

Identifier = Annotated[str, Field(pattern=r"^\S+$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Offset = tuple[NonNegativeInt, PositiveInt]
Status = Literal["mapped", "ambiguous", "review", "unmapped", "version_changed"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Locator(Record):
    page_number: PositiveInt | None = None
    page_range: tuple[PositiveInt, PositiveInt] | None = None
    slide: PositiveInt | None = None
    shape_id: NonNegativeInt | None = None
    paragraph_index: NonNegativeInt | None = None
    table_index: NonNegativeInt | None = None
    line_start: PositiveInt | None = None
    line_end: PositiveInt | None = None
    sheet: str | None = Field(default=None, min_length=1)
    row: PositiveInt | None = None
    cell_range: Identifier | None = None

    @property
    def pages(self) -> tuple[int, int] | None:
        return (self.page_number, self.page_number) if self.page_number else self.page_range

    @model_validator(mode="after")
    def check_ranges(self) -> Self:
        if self.page_number and self.page_range:
            raise ValueError("Specify one page or one page range")
        if self.page_range and self.page_range[0] > self.page_range[1]:
            raise ValueError("Reversed page range")
        if self.line_end and (not self.line_start or self.line_end < self.line_start):
            raise ValueError("Invalid line range")
        if self.cell_range:
            left, top, right, bottom = range_boundaries(self.cell_range)
            if not self.sheet or not all((left, top, right, bottom)) or left > right or top > bottom:
                raise ValueError("Expected a sheet and a bounded cell range")
            if self.row and not top <= self.row <= bottom:
                raise ValueError("Row outside cell range")
        return self


class EvidenceTarget(Record):
    evidence_id: Identifier
    document_id: Identifier | None = None
    document_number: str | None = Field(default=None, min_length=1)
    document_family_id: Identifier | None = None
    document_version: Identifier | None = None
    source_hash: Digest | None = None
    hash_scope: Literal["file", "origin"] = "file"
    block_id: Identifier | None = None
    chunk_id: Identifier | None = None
    locator: Locator = Locator()
    char_range: Offset | None = None
    evidence_text_or_fact: str

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        if not self.document_id and not (self.document_number or "").strip():
            raise ValueError("Expected document_id or document_number")
        if self.char_range and (not self.block_id or self.char_range[0] >= self.char_range[1]):
            raise ValueError("A character interval needs a block and positive length")
        return self


class ChunkRef(Record):
    document_id: Identifier
    document_version: Identifier
    source_hash: Digest
    block_id: Identifier
    chunk_id: Identifier


class IndexedChunk(ChunkRef):
    document_family_id: Identifier | None = None
    document_number: str | None = Field(default=None, min_length=1)
    origin_hash: Digest | None = None
    locator: Locator = Locator()
    char_range: Offset | None = None
    text: str = Field(min_length=1)
    unverified: bool = False

    @model_validator(mode="after")
    def check_length(self) -> Self:
        if self.char_range and self.char_range[1] - self.char_range[0] != len(self.text):
            raise ValueError("Offsets must cover the exact stored text")
        return self

    def ref(self) -> ChunkRef:
        return ChunkRef(**{k: getattr(self, k) for k in ChunkRef.model_fields})


class MappingResult(Record):
    evidence_id: Identifier
    status: Status
    reasons: tuple[str, ...]
    confirmed: tuple[ChunkRef, ...] = ()
    possible: tuple[ChunkRef, ...] = ()


class Group(Record):
    id: Identifier
    any_of: tuple[Identifier, ...] = Field(min_length=1)


class GroupResult(Group):
    confirmed: tuple[ChunkRef, ...]
    possible: tuple[ChunkRef, ...]
    complete: bool

    def hit_bounds(self, ranked: tuple[ChunkRef, ...], k: int, *, exhausted: bool = False) -> tuple[int, int]:
        if k < 1:
            raise ValueError("k must be positive")
        if set(ranked[:k]).intersection(self.confirmed):
            return 1, 1
        return (0, 0) if self.complete and (len(ranked) >= k or exhausted) else (0, 1)


class Request(Record):
    chunks: tuple[IndexedChunk, ...]
    evidence: tuple[EvidenceTarget, ...]
    groups: tuple[Group, ...] = ()

    @model_validator(mode="after")
    def check_keys(self) -> Self:
        ids = {e.evidence_id for e in self.evidence}
        if len(ids) != len(self.evidence) or len({g.id for g in self.groups}) != len(self.groups):
            raise ValueError("Duplicate evidence or group ID")
        chunk_keys = {(c.document_id, c.document_version, c.source_hash, c.chunk_id) for c in self.chunks}
        if len(chunk_keys) != len(self.chunks):
            raise ValueError("Duplicate versioned chunk")
        for group in self.groups:
            if not ids.issuperset(group.any_of) or len(set(group.any_of)) != len(group.any_of):
                raise ValueError("Unknown or repeated any_of member")
        return self


class Report(Record):
    input_sha256: Digest
    evidence: tuple[MappingResult, ...]
    groups: tuple[GroupResult, ...]


def normalize(text: str) -> str:
    def compact(value: str) -> str:
        return re.sub(r"(?<!\d) | (?!\d)", "", " ".join(value.split()))

    normalized = unicodedata.normalize("NFKC", text)
    lines = [row for row in normalized.splitlines() if row.strip()]
    if not lines or not all("|" in row for row in lines):
        return compact(normalized)
    rows = [compact(row).removeprefix("|").removesuffix("|").split("|") for row in lines]
    if len(rows) > 1 and all(re.fullmatch(r":?-{2,}:?", cell) for cell in rows[1]):
        rows.pop(1)
    return "\n".join("|".join(cells) for cells in rows)


def _locator_issue(expected: Locator, actual: Locator) -> str | None:
    missing = False
    for name in ("slide", "shape_id", "paragraph_index", "table_index", "sheet", "row"):
        wanted, seen = getattr(expected, name), getattr(actual, name)
        if wanted is not None and wanted != seen:
            if seen is not None:
                return "locator_conflict"
            missing = True
    for wanted, seen in (
        (expected.pages, actual.pages),
        ((expected.line_start, expected.line_end or expected.line_start),
         (actual.line_start, actual.line_end or actual.line_start)),
    ):
        if not wanted or wanted[0] is None:
            continue
        if not seen or seen[0] is None:
            missing = True
        elif seen[1] < wanted[0] or seen[0] > wanted[1]:
            return "locator_conflict"
        elif not wanted[0] <= seen[0] <= seen[1] <= wanted[1]:
            missing = True
    if expected.cell_range:
        if not actual.cell_range:
            missing = True
        elif range_boundaries(actual.cell_range) != range_boundaries(expected.cell_range):
            return "locator_conflict"
    return "incomplete_locator" if missing else None


def _anchor_pattern(anchor: str) -> re.Pattern[str]:
    joiners = r".\-\u2010-\u2013−"
    left = rf"(?<![A-Za-z0-9_/+{joiners}])" if anchor[0].isascii() and anchor[0].isalnum() else ""
    if re.match(r"\d{3}(?!\d)", anchor):
        left += r"(?<!\d,)"
    right = r"(?!/\w)" if anchor[-1].isalnum() or anchor[-1] in "%‰‱" else ""
    if anchor[-1].isascii() and anchor[-1].isalnum():
        numeric = re.search(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?$", anchor)
        continuation = r"\w" if numeric else r"[A-Za-z0-9_]"
        right += rf"(?!{continuation}|[+%‰‱°]|[{joiners}][A-Za-z0-9_])"
        if numeric:
            right += r"(?!,\d{3}(?!\d))"
    return re.compile(left + re.escape(anchor) + right)


def _anchor(gold: EvidenceTarget, chunk: IndexedChunk, anchor: str) -> str | None:
    text = chunk.text
    pattern = _anchor_pattern(anchor)
    if gold.char_range:
        if not chunk.char_range:
            return "missing_offsets"
        start, end = gold.char_range
        a, b = chunk.char_range
        if start < a or end > b:
            return "partial_interval" if a < end and b > start else "interval_conflict"
        if normalize(text[start - a:end - a]) != anchor:
            return "anchor_mismatch"
        prefix = normalize(text[:start - a] + anchor[0])[:-1]
        suffix = normalize(anchor[-1] + text[end - a:])[1:]
        if not pattern.match(prefix + anchor + suffix, len(prefix)):
            return "partial_token"
        return None
    body = normalize(text)
    if anchor not in body:
        return "anchor_mismatch"
    hits = list(pattern.finditer(body))
    if not hits:
        return "partial_token"
    return "repeated_anchor" if len(hits) > 1 else None


def map_evidence(gold: EvidenceTarget, chunks: tuple[IndexedChunk, ...]) -> MappingResult:
    def result(status, reasons, confirmed=(), possible=()):
        return MappingResult(evidence_id=gold.evidence_id, status=status, reasons=tuple(sorted(reasons)),
                             confirmed=tuple(c.ref() for c in confirmed), possible=tuple(c.ref() for c in possible))

    same = [c for c in chunks if (not gold.document_id or gold.document_id == c.document_id)
            and (not gold.document_number or gold.document_number == c.document_number)
            and (not gold.document_family_id or gold.document_family_id == c.document_family_id)]
    if not same:
        if gold.document_family_id and any(c.document_family_id == gold.document_family_id for c in chunks):
            return result("version_changed", {"family_member_changed"})
        return result("unmapped", {"document_not_found"})
    versions = [c for c in same if not gold.document_version or gold.document_version == c.document_version]
    exact = [c for c in versions if not gold.source_hash or
             gold.source_hash == (c.source_hash if gold.hash_scope == "file" else c.origin_hash)]
    if not exact:
        reason = "document_version_mismatch" if not versions else "source_hash_mismatch"
        if versions and gold.hash_scope == "origin" and not any(c.origin_hash for c in versions):
            return result("review", {"origin_hash_unavailable"})
        return result("version_changed", {reason})
    anchor = normalize(gold.evidence_text_or_fact)
    if not anchor:
        return result("unmapped", {"empty_anchor"})
    review = set()
    if not gold.source_hash:
        review.add("missing_source_hash")
    if not gold.document_version:
        review.add("missing_version")
    if sum(c.isalnum() for c in anchor) < 4:
        review.add("short_anchor")
    confirmed, possible, rejected, uncertain = [], [], set(), set()
    for c in exact:
        if (gold.chunk_id and gold.chunk_id != c.chunk_id) or (gold.block_id and gold.block_id != c.block_id):
            rejected.add("key_conflict")
            continue
        loc = _locator_issue(gold.locator, c.locator)
        if loc == "locator_conflict":
            rejected.add(loc)
            continue
        issue = _anchor(gold, c, anchor)
        if issue in ("anchor_mismatch", "partial_token", "interval_conflict"):
            rejected.add(issue)
            continue
        if issue or loc or c.unverified:
            possible.append(c)
            uncertain.update(x for x in (issue, loc, "unverified_chunk" if c.unverified else None) if x)
        else:
            confirmed.append(c)
    if not confirmed and not possible:
        return result("unmapped", rejected)
    identities = {(c.document_id, c.document_version, c.source_hash, c.block_id) for c in confirmed}
    if len(confirmed) > 1 and (not gold.char_range or len(identities) > 1):
        return result("ambiguous", review | uncertain | {"multiple_locations"}, possible=confirmed + possible)
    if review or not confirmed or (not gold.char_range and any(not c.unverified for c in possible)):
        return result("review", review | uncertain, possible=confirmed + possible)
    return result("mapped", {"anchor_match", gold.hash_scope + "_hash_match"} | uncertain,
                  confirmed, possible)


def combine_group(group: Group, by_id: dict[str, MappingResult]) -> GroupResult:
    members = [by_id[key] for key in group.any_of]
    confirmed = tuple(dict.fromkeys(c for member in members for c in member.confirmed))
    possible = tuple(dict.fromkeys(c for member in members for c in member.possible if c not in confirmed))
    return GroupResult(id=group.id, any_of=group.any_of, confirmed=confirmed, possible=possible,
                       complete=all(m.status == "mapped" for m in members) and not possible)


def align(request: Request) -> Report:
    outcomes = {e.evidence_id: map_evidence(e, request.chunks) for e in request.evidence}
    groups = tuple(combine_group(g, outcomes) for g in request.groups)
    return Report(input_sha256=hashlib.sha256(request.model_dump_json().encode()).hexdigest(),
                  evidence=tuple(outcomes.values()), groups=groups)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="JSON file with chunks, evidence and groups")
    parser.add_argument("--output", type=Path, help="Write a new report file instead of stdout")
    args = parser.parse_args()
    try:
        report = align(Request.model_validate_json(args.request.read_bytes())).model_dump_json(indent=2)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                print(report, file=stream)
        else:
            print(report)
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        parser.error(f"Invalid request ({first['type']})")
    except OSError as exc:
        parser.error(exc.strerror)


if __name__ == "__main__":
    main()
