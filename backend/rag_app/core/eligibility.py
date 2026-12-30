from collections.abc import Callable
from datetime import date, timedelta
from itertools import product

from .models import Document, Plan, Principal

_CITY = "市级"
_GENERAL = "不限"
_STAFF = frozenset({"staff", "publisher", "admin"})
_PUBLISHERS = frozenset({"publisher", "admin"})


def _in_scope(document: Document, actor: Principal) -> bool:
    return (
        actor.user_id != "anonymous"
        and (document.region or _CITY) in actor.regions
        and (
            not document.departments
            or any(
                dept.strip() and dept in actor.departments
                for dept in document.departments
            )
        )
    )


def visible(document: Document, principal: Principal) -> bool:
    if document.visibility == "public":
        return True
    if not _in_scope(document, principal):
        return False
    if principal.user_id == document.owner:
        return True
    if _STAFF.isdisjoint(principal.roles):
        return False
    return any(role.strip() and role in principal.roles for role in document.roles)


def can_publish(document: Document, actor: Principal) -> bool:
    return (
        not _PUBLISHERS.isdisjoint(actor.roles)
        and _in_scope(document, actor)
        and visible(document, actor)
    )


def valid_on(document: Document, day: date) -> bool:
    if document.status == "PENDING_REVIEW":
        return False
    if document.effective_from is None and document.domain == "civic":
        return False
    if document.effective_from and day < document.effective_from:
        return False
    if document.effective_to is None:
        return document.status == "ACTIVE"
    return day <= document.effective_to


def _scope(document: Document) -> tuple[str, str, str]:
    return (
        document.region or _CITY,
        document.service_item,
        document.applicable_object or _GENERAL,
    )


def _same_policy(old: Document, new: Document) -> bool:
    return (
        old.domain == new.domain
        and old.document_family_id == new.document_family_id
        and _scope(old) == _scope(new)
    )


def _same_chain(old: Document, new: Document) -> bool:
    return (
        _same_policy(old, new)
        and old.visibility == new.visibility
        and old.owner == new.owner
        and set(old.roles) == set(new.roles)
        and set(old.departments) == set(new.departments)
    )


def _widens_access(old: Document, new: Document) -> bool:
    if old.visibility == "public" or not _same_policy(old, new):
        return False
    return (
        new.visibility == "public"
        or not set(new.roles).issubset(old.roles)
        or (new.owner is not None and new.owner != old.owner)
        or (
            bool(old.departments)
            and (
                not new.departments
                or not set(new.departments).issubset(old.departments)
            )
        )
    )


def _revise(document: Document, **changes) -> Document:
    return Document(**(document.model_dump() | changes))


def _version(document: Document) -> tuple[str, str, str, str]:
    return (
        document.domain,
        document.document_family_id,
        document.document_number,
        document.document_version,
    )


def publish(existing: tuple[Document, ...], document: Document) -> tuple[Document, ...]:
    """Append a revision or update the status of an existing upload."""
    records = {d.document_id: d for d in existing}
    version = _version(document)
    stored = records.get(document.document_id) or next(
        (d for d in existing if _version(d) == version), None
    )
    if stored:
        if (
            _version(stored) != version
            or stored.source_hash != document.source_hash
            or not _same_chain(stored, document)
        ):
            raise ValueError("document ID or version already in use")
        if stored.document_id != document.document_id:
            return existing
        if stored.status == "ACTIVE" and document.status in {"DEPRECATED", "EXPIRED"}:
            if document.effective_to is None or (
                stored.effective_to and document.effective_to > stored.effective_to
            ):
                raise ValueError(
                    "retirement must close the existing effective interval"
                )
            records[stored.document_id] = _revise(
                stored, status=document.status, effective_to=document.effective_to
            )
            return tuple(records.values())
        if stored.status != "PENDING_REVIEW" or document.status != "ACTIVE":
            return existing
        if _revise(stored, status="ACTIVE") != document:
            raise ValueError("approval cannot change submission metadata")

    if any(_widens_access(d, document) for d in existing):
        raise ValueError("revision cannot widen restricted access")

    start = document.effective_from
    prior = None
    if document.supersedes:
        prior = records.get(document.supersedes)
        if (
            prior is None
            or not _same_chain(prior, document)
            or prior.status == "PENDING_REVIEW"
        ):
            raise ValueError("unknown or incompatible predecessor")
    if document.status == "PENDING_REVIEW":
        records[document.document_id] = document
        return tuple(records.values())

    if prior is None and start:
        versions = [
            d
            for d in existing
            if d.document_number == document.document_number
            and d.status != "PENDING_REVIEW"
            and d.effective_from
            and _same_chain(d, document)
        ]
        prior = max(versions, key=lambda d: d.effective_from, default=None)
    if prior is not None:
        if not start or not prior.effective_from or start <= prior.effective_from:
            raise ValueError("replacement must start after its predecessor")
        if any(
            d.supersedes == prior.document_id and d.status != "PENDING_REVIEW"
            for d in existing
        ):
            raise ValueError("predecessor already replaced")
        if prior.status == "ACTIVE" or (
            prior.effective_to and prior.effective_to >= start
        ):
            records[prior.document_id] = _revise(
                prior,
                status="DEPRECATED" if prior.status == "ACTIVE" else prior.status,
                effective_to=min(
                    prior.effective_to or date.max, start - timedelta(days=1)
                ),
            )
        document = _revise(document, supersedes=prior.document_id)
    records[document.document_id] = document
    return tuple(records.values())


def _filters(plan: Plan, name: str) -> tuple[str, ...]:
    value = getattr(plan.query, name)
    return (value,) if value else plan.entities.get(name, ())


def _preferred(
    documents: tuple[Document, ...], region: str, applicant: str
) -> tuple[Document, ...]:
    by_item = {}
    for d in documents:
        area, item, target = _scope(d)
        if region and area not in {region, _CITY}:
            continue
        if applicant and target not in {applicant, _GENERAL}:
            continue
        score = (area == (region or _CITY), target == (applicant or _GENERAL))
        by_item.setdefault(item, {}).setdefault(score, []).append(d)
    return tuple(d for ranks in by_item.values() for d in ranks[max(ranks)])


def _snapshot(
    catalog: dict[str, Document], document_ids: tuple[str, ...], day: date
) -> tuple[tuple[Document, ...], tuple[Document, ...]]:
    predecessors = {
        d.document_id: d.supersedes
        for d in catalog.values()
        if d.supersedes in catalog
        and d.status != "PENDING_REVIEW"
        and d.effective_from
        and d.effective_from <= day
        and _same_chain(catalog[d.supersedes], d)
    }
    replaced = set(predecessors.values())
    ids_with_live_successor = set()
    if document_ids:
        for latest in predecessors.keys() - replaced:
            if not valid_on(catalog[latest], day):
                continue
            older = predecessors[latest]
            while older and older not in ids_with_live_successor:
                ids_with_live_successor.add(older)
                older = predecessors.get(older)
    current, expired = [], []
    for d in catalog.values():
        if document_ids and (
            d.document_id not in document_ids or d.document_id in ids_with_live_successor
        ):
            continue
        if d.document_id not in replaced and valid_on(d, day):
            current.append(d)
        elif (
            d.status != "PENDING_REVIEW"
            and d.effective_from
            and d.effective_from <= day
        ):
            expired.append(d)
    return tuple(current), tuple(expired)


def _districts_differ(
    current: tuple[Document, ...], city: tuple[Document, ...], applicant: str,
    same_content: Callable[[Document, Document], bool],
) -> bool:
    districts = {}
    for d in current:
        if d.region and d.region != _CITY:
            districts.setdefault(d.region, []).append(d)
    by_item = {d.service_item: d for d in city}
    for region, rules in districts.items():
        for rule in _preferred(tuple(rules), region, applicant):
            general = by_item.get(rule.service_item)
            if not general or not same_content(general, rule):
                return True
    return False


def resolve_visible(
    documents: tuple[Document, ...], plan: Plan, days: tuple[date, ...],
    *, same_content: Callable[[Document, Document], bool] | None = None,
) -> tuple[tuple[Document, ...], str | None]:
    """Resolve versions, precedence and conflicts on an ACL-filtered catalog."""
    query = plan.query
    if plan.clarify or plan.entities.get("unmatched_source"):
        return (), None
    items = _filters(plan, "service_item")
    regions = _filters(plan, "region")
    applicants = _filters(plan, "applicable_object")
    scoped = bool(items or query.document_ids)
    catalog = {
        d.document_id: d
        for d in documents
        if d.domain == query.domain and (not items or d.service_item in items)
    }
    allowed = {}
    reason = None
    for day in days:
        current, expired = _snapshot(catalog, query.document_ids, day)
        if not scoped and not regions and not applicants:
            allowed.update((d.document_id, d) for d in current)
            continue
        selected = set()
        for region, applicant in product(regions or ("",), applicants or ("",)):
            active = _preferred(current, region, applicant)
            if (
                same_content and region == _CITY and not plan.entities.get("region")
                and _districts_differ(current, active, applicant, same_content)
            ):
                return (), "MISSING_REGION"
            if scoped:
                covered = {d.service_item for d in active}
                if any(
                    d.service_item not in covered
                    for d in _preferred(expired, region, applicant)
                ):
                    reason = "REPEALED"
            sources = {}
            for d in active:
                if (
                    scoped
                    and d.domain == "civic"
                    and d.service_item
                    and sources.setdefault(_scope(d), d.source_hash) != d.source_hash
                ):
                    return (), "CONFLICT"
                selected.add(d.document_id)
        allowed.update((d.document_id, d) for d in current if d.document_id in selected)
    return tuple(allowed.values()), reason


def eligible_on(allowed: tuple[Document, ...], plan: Plan, day: date) -> tuple[Document, ...]:
    """Restrict already authorized evidence to the rules preferred on one day."""
    return resolve_visible(allowed, plan, (day,))[0]


def _resolve(
    documents: tuple[Document, ...], principal: Principal, plan: Plan, today: date
) -> tuple[tuple[Document, ...], str | None]:
    catalog = tuple(d for d in documents if visible(d, principal))
    return resolve_visible(catalog, plan, plan.query.compare_dates or (plan.query.as_of or today,))


def eligible(
    documents: tuple[Document, ...], principal: Principal, plan: Plan, today: date
) -> tuple[Document, ...]:
    return _resolve(documents, principal, plan, today)[0]


def disposition(
    documents: tuple[Document, ...], principal: Principal, plan: Plan, today: date
) -> str | None:
    return _resolve(documents, principal, plan, today)[1]
