from typing import NamedTuple


class Anchor(NamedTuple):
    document_id: str
    quote: str
    leaves: tuple[int, ...] = ()


class Case(NamedTuple):
    source: str
    task: str
    question: str
    points: tuple[str, ...] = ()
    anchors: tuple[Anchor, ...] = ()
    tags: tuple[str, ...] = ()
    reason: str = "OK"
    at: str = "2026-10-01"
    region: str | None = None
    applicant: str | None = None
