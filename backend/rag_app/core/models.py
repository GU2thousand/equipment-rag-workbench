import re
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

Domain = Literal["civic", "equipment"]
Status = Literal["ACTIVE", "DEPRECATED", "EXPIRED", "PENDING_REVIEW"]

_Id = Annotated[str, Field(pattern=r"^\.*[\p{L}\p{Nd}_:-][\p{L}\p{Nd}_.:-]*$")]
_Positive = Annotated[int, Field(gt=0, strict=True)]
_Index = Annotated[int, Field(ge=0, strict=True)]
_Filter = Annotated[str, Field(max_length=256)]
_QueryText = Annotated[str, Field(max_length=2000)]


def _ordered(bounds: tuple[int, int]) -> tuple[int, int]:
    if bounds[1] < bounds[0]:
        raise ValueError("range ends before it starts")
    return bounds


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class Document(_Model):
    document_id: _Id
    document_family_id: _Id
    document_number: str
    document_version: str
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: str
    domain: Domain = "civic"
    filename: str = ""
    source_reference: str = ""
    region: str = ""
    service_item: str = ""
    applicable_object: str = ""
    effective_from: date | None = None
    effective_to: date | None = None
    status: Status = "ACTIVE"
    supersedes: _Id | None = None
    aliases: tuple[str, ...] = ()
    visibility: Literal["public", "restricted"] = "public"
    roles: tuple[str, ...] = ()
    departments: tuple[str, ...] = ()
    owner: str | None = None
    publisher: str = ""
    published_on: date | None = None
    acquired_on: date | None = None
    license: str = ""
    synthetic: bool = True

    @field_validator("filename")
    @classmethod
    def safe_filename(cls, value: str) -> str:
        if value.endswith((".", " ")) or re.search(r'[/\\:\x00-\x1f\x7f]', value):
            raise ValueError("filename must be a single filename")
        return value

    @field_validator("source_reference")
    @classmethod
    def safe_reference(cls, value: str) -> str:
        if not value:
            return value
        if re.fullmatch(r"synthetic://[\w:-][\w.:-]*(?:/[\w:-][\w.:-]*)*", value):
            return value
        if not re.match(r"https?://[^/]", value) or re.search(r"[\\?#\s\x00-\x1f\x7f]", value):
            raise ValueError("expected a synthetic URI or public source URL")
        url = HttpUrl(value)
        host = (url.host or "").rstrip(".")
        if (
            url.username is not None or url.password is not None
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host)
            or host.endswith((".localhost", ".local", ".internal", ".lan"))
        ):
            raise ValueError("source must use a public hostname without credentials")
        return value

    @model_validator(mode="after")
    def ordered_dates(self) -> Self:
        if self.effective_from and self.effective_to and self.effective_from > self.effective_to:
            raise ValueError("effective_to precedes effective_from")
        return self


class Locator(_Model):
    page_number: _Positive | None = None
    page_range: Annotated[tuple[_Positive, _Positive], AfterValidator(_ordered)] | None = None
    slide_number: _Positive | None = None
    paragraph_index: _Index | None = None
    sheet_name: str | None = None
    row: _Positive | None = None
    cell_range: str | None = None
    table_id: _Id | None = None
    row_id: _Id | None = None
    block_index: _Index | None = None


class Block(_Model):
    block_id: _Id
    original_text: str
    normalized_text: str = ""
    kind: str = "text"
    locator: Locator = Locator()
    heading_path: tuple[str, ...] = ()
    section_path: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    cells: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    footnotes: tuple[str, ...] = ()
    confidence: float | None = None
    table_title: str = ""
    column_positions: tuple[float, ...] = ()


class Parsed(_Model):
    document: Document
    blocks: tuple[Block, ...]
    parser_version: str = "native-v1"
    provider: str = "native"
    warnings: tuple[str, ...] = ()
    needs_review: bool = False


class Chunk(_Model):
    chunk_id: _Id
    document: Document
    block_id: _Id
    text: str
    locator: Locator = Locator()
    parent_id: _Id | None = None
    parent_text: str = ""
    search_text: str = ""
    heading_path: tuple[str, ...] = ()
    section_path: tuple[str, ...] = ()
    footnotes: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    cells: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    repeated_units: tuple[str, ...] = ()
    printed_header: str | None = None
    table_title: str = ""
    original_text: str = ""
    normalized_text: str = ""
    char_range: Annotated[tuple[_Index, _Index], AfterValidator(_ordered)] | None = None


class Principal(_Model):
    user_id: _Id = "anonymous"
    roles: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    departments: tuple[str, ...] = ()


class Query(_Model):
    question: _QueryText
    domain: Domain = "civic"
    region: _Filter = ""
    service_item: _Filter = ""
    applicable_object: _Filter = ""
    as_of: date | None = None
    compare_dates: tuple[date, ...] = Field(default=(), max_length=32)
    history: tuple[_QueryText, ...] = Field(default=(), max_length=8)
    document_ids: tuple[Annotated[_Id, Field(max_length=256)], ...] = Field(default=(), max_length=512)
    page_number: _Positive | None = None
    slide_number: _Positive | None = None


class Plan(_Model):
    query: Query
    normalized: str
    variants: tuple[str, ...]
    intents: tuple[str, ...] = ()
    entities: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    sources: tuple[_Id, ...] = ()
    models: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    clarify: str | None = None
    rewrite_reason: str = ""

    @model_validator(mode="after")
    def includes_question(self) -> Self:
        if self.query.question not in self.variants:
            raise ValueError("variants must include the original question")
        return self


class Options(_Model):
    strategy: Literal["window", "row", "parent", "title", "summary", "questions"] = "title"
    understand: bool = True
    rewrite: bool = True
    mode: Literal["dense", "bm25", "hybrid"] = "hybrid"
    rerank: bool = False
    threshold: float = Field(default=0.0, ge=0, le=1)
    selection: Literal["fixed", "dynamic", "priority", "coverage"] = "coverage"
    top_k: _Positive = 10
    final_k: _Positive = 6
    max_chars: _Positive = 6000
    verify: bool = True
    dense_ms: _Positive = 300
    bm25_ms: _Positive = 180
    rerank_ms: _Positive = 300
    generation_ms: _Positive = 2500
    version_filter: bool = True


class Hit(_Model):
    chunk: Chunk
    score: float
    lanes: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    rerank_score: float | None = None


class Evidence(_Model):
    citation_id: _Id
    chunk: Chunk
    text: str
    members: tuple[Chunk, ...] = ()


class Retrieval(_Model):
    candidates: tuple[Hit, ...] = ()
    context: tuple[Evidence, ...] = ()
    trace: dict = Field(default_factory=dict)
    timings_ms: dict[str, float] = Field(default_factory=dict)
    degraded: tuple[str, ...] = ()
    error: str | None = None


class Claim(_Model):
    claim_id: _Id
    citation_id: _Id
    document_id: _Id
    document_number: str
    document_version: str
    chunk_id: _Id
    original_quote: str
    text: str
    locator: Locator = Locator()
    parent_id: _Id | None = None
    object: str = ""
    attribute: str = ""
    value: str = ""
    unit: str = ""
    effective_date: date | None = None
    support: str = "extractive"


class Answer(_Model):
    status: Literal["answered", "refused", "clarify", "system_error"]
    answer: str
    reason_code: str
    claims: tuple[Claim, ...] = ()
    citations: tuple[_Id, ...] = ()
    calculations: tuple[dict, ...] = ()
    usage: dict = Field(default_factory=dict)
    verified: bool = False

    @model_validator(mode="after")
    def no_facts_on_failure(self) -> Self:
        if self.status != "answered" and (self.claims or self.citations or self.calculations):
            raise ValueError("only an answered question can return facts")
        return self


class Result(_Model):
    request_id: _Id
    trace_id: _Id
    run_id: _Id
    plan: Plan
    retrieval: Retrieval
    answer: Answer
    timings_ms: dict[str, float] = Field(default_factory=dict)
    cache_status: str = "disabled"
