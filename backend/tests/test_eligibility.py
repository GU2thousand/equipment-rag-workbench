from datetime import date
from hashlib import sha256

import pytest
from rag_app.core.eligibility import (
    can_publish,
    disposition,
    eligible,
    publish,
    valid_on,
    visible,
)
from rag_app.core.models import Document, Plan, Principal, Query

FIRST = date(2025, 1, 1)
LAST = date(2025, 12, 31)
SWITCH = date(2026, 1, 1)
TODAY = date(2026, 10, 1)
GUEST = Principal()


def policy(version="2025", **changes):
    fields = {
        "document_id": f"renewal-{version}",
        "document_family_id": "renewal",
        "document_number": "岚便〔2025〕32号",
        "document_version": version,
        "source_hash": sha256(f"改版 {version}，办理时限五天".encode()).hexdigest(),
        "title": "社区阅读室续期办法",
        "region": "石桥区",
        "service_item": "阅读室续期",
        "applicable_object": "社会组织",
        "effective_from": FIRST if version == "2025" else SWITCH,
    }
    return Document(**(fields | changes))


def plan(*, entities=None, **changes):
    question = "社区阅读室如何续期？"
    fields = {
        "question": question,
        "region": "石桥区",
        "service_item": "阅读室续期",
        "applicable_object": "社会组织",
    }
    return Plan(
        query=Query(**(fields | changes)),
        normalized=question,
        variants=(question,),
        entities=entities or {},
    )


def test_cvr08_current_claim_cannot_reuse_old_evidence_even_for_the_same_value():
    old = policy()
    current = policy("2026", supersedes=old.document_id, source_hash=old.source_hash)
    docs = old, current
    assert eligible(docs, GUEST, plan(), TODAY) == (current,)
    assert eligible(docs, GUEST, plan(document_ids=(old.document_id,)), TODAY) == ()
    assert eligible(docs, GUEST, plan(as_of=LAST), TODAY) == (old,)


def test_cvr07_explicit_comparison_keeps_both_versions_only_for_their_own_days():
    old, current = publish((policy(),), policy("2026"))
    assert old.status == "DEPRECATED" and old.effective_to == LAST
    assert current.supersedes == old.document_id
    docs = current, old
    assert eligible(docs, GUEST, plan(compare_dates=(LAST, SWITCH, TODAY)), TODAY) == (
        old,
        current,
    )
    assert eligible(docs, GUEST, plan(), LAST) == (old,)
    assert eligible(docs, GUEST, plan(), SWITCH) == (current,)
    assert not valid_on(old, SWITCH) and not valid_on(current, LAST)
    assert disposition(docs, GUEST, plan(compare_dates=(LAST, SWITCH)), TODAY) is None


def test_pinned_superseded_version_is_unavailable_but_the_policy_is_still_in_force():
    old, current = publish((policy(),), policy("2026"))
    docs = current, old
    pin = (old.document_id,)
    assert eligible(docs, GUEST, plan(document_ids=pin), TODAY) == ()
    assert disposition(docs, GUEST, plan(document_ids=pin), TODAY) is None
    assert eligible(docs, GUEST, plan(document_ids=pin, as_of=LAST), TODAY) == (old,)
    comparison = plan(document_ids=pin, compare_dates=(LAST, SWITCH))
    assert eligible(docs, GUEST, comparison, TODAY) == (old,)
    assert disposition(docs, GUEST, comparison, TODAY) is None


def test_pinned_repeal_depends_on_the_last_effective_successor_for_each_date():
    old = policy(status="EXPIRED", effective_to=LAST)
    middle = policy("2026", supersedes=old.document_id, effective_from=date(2026, 2, 1))
    newest = policy("2026b", effective_from=date(2026, 5, 1), effective_to=TODAY)
    docs = publish((old, middle), newest)
    pinned = plan(document_ids=(old.document_id,))
    assert disposition(docs, GUEST, pinned, SWITCH) == "REPEALED"
    assert disposition(docs, GUEST, pinned, TODAY) is None
    assert eligible(docs, GUEST, pinned, TODAY) == ()
    assert disposition(docs, GUEST, pinned, date(2026, 10, 2)) == "REPEALED"


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "PENDING_REVIEW"},
        {"visibility": "restricted", "roles": ("staff",)},
        {"region": "云溪区"},
        {"applicable_object": "家庭"},
        {"document_family_id": "separate"},
    ],
)
def test_pinned_repeal_is_not_masked_by_an_inapplicable_successor(changes):
    old = policy(status="EXPIRED", effective_to=LAST)
    other = policy("2026", supersedes=old.document_id, **changes)
    pinned = plan(document_ids=(old.document_id,))
    assert disposition((old,), GUEST, pinned, TODAY) == "REPEALED"
    assert disposition((old, other), GUEST, pinned, TODAY) == "REPEALED"
    assert eligible((old, other), GUEST, pinned, TODAY) == ()


@pytest.mark.parametrize("status", ["ACTIVE", "DEPRECATED", "EXPIRED"])
def test_dates_are_inclusive_and_lapsed_policy_is_distinct_from_unknown_time(status):
    d = policy(status=status, effective_to=LAST)
    assert not valid_on(d, date(2024, 12, 31))
    assert valid_on(d, FIRST) and valid_on(d, LAST)
    assert not valid_on(d, SWITCH)
    assert disposition((d,), GUEST, plan(), SWITCH) == "REPEALED"
    assert disposition((d,), GUEST, plan(), date(2024, 12, 31)) is None
    undated = policy(status=status, effective_from=None)
    assert not valid_on(undated, TODAY)
    assert disposition((undated,), GUEST, plan(), TODAY) is None


@pytest.mark.parametrize("status", ["DEPRECATED", "EXPIRED"])
def test_closed_status_without_a_known_end_cannot_support_a_historical_claim(status):
    d = policy(status=status)
    assert not valid_on(d, FIRST)
    assert disposition((d,), GUEST, plan(), TODAY) == "REPEALED"


def test_undated_equipment_and_civic_records_do_not_share_an_eligibility_rule():
    manual = policy(domain="equipment", effective_from=None)
    docs = manual, policy()
    assert valid_on(manual, TODAY)
    assert eligible(docs, GUEST, plan(domain="equipment"), TODAY) == (manual,)
    assert eligible(docs, GUEST, plan(), TODAY) == (policy(),)


def test_pending_confirmation_and_stale_uploads_are_idempotent():
    old = policy()
    pending = policy("2026", status="PENDING_REVIEW", supersedes=old.document_id)
    staged = publish((old,), pending)
    assert staged == (old, pending)
    assert eligible(staged, GUEST, plan(), TODAY) == (old,)
    approved = policy("2026", supersedes=old.document_id)
    saved = publish(staged, approved)
    assert len(saved) == 2
    assert eligible(saved, GUEST, plan(), TODAY) == (approved,)
    for retry in (approved, pending, old, policy("2026", document_id="second-upload")):
        assert publish(saved, retry) == saved


def test_retirement_closes_a_version_and_a_retry_cannot_reactivate_it():
    old = policy()
    retired = policy(status="EXPIRED", effective_to=LAST)
    saved = publish((old,), retired)
    assert saved == (retired,)
    assert publish(saved, old) == saved
    assert eligible(saved, GUEST, plan(as_of=LAST), TODAY) == (retired,)
    assert disposition(saved, GUEST, plan(), TODAY) == "REPEALED"


def test_replacement_cannot_reopen_a_gap_or_resurrect_a_predecessor():
    old = policy(effective_to=date(2025, 10, 31), status="EXPIRED")
    current = policy("2026", effective_to=date(2026, 5, 31), status="EXPIRED")
    docs = publish((old,), current)
    assert docs[0] == old
    assert eligible(docs, GUEST, plan(as_of=LAST), TODAY) == ()
    assert disposition(docs, GUEST, plan(), TODAY) == "REPEALED"
    direct = policy(), policy("2026", supersedes=old.document_id, effective_to=SWITCH)
    assert eligible(direct, GUEST, plan(), TODAY) == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"document_id": "renewal-2025"},
        {"document_version": "2025"},
        {"supersedes": "unknown"},
        {"effective_from": FIRST},
        {"supersedes": "renewal-2025", "effective_from": None},
        {"supersedes": "renewal-2025", "document_family_id": "separate"},
        {"supersedes": "renewal-2025", "domain": "equipment"},
        {"supersedes": "renewal-2025", "region": "云溪区"},
        {"supersedes": "renewal-2025", "service_item": "场地申请"},
        {"supersedes": "renewal-2025", "applicable_object": "家庭"},
        {"supersedes": "renewal-2025", "visibility": "restricted"},
    ],
)
def test_reject_conflicting_identity_or_invalid_replacement(changes):
    with pytest.raises(ValueError):
        publish((policy(),), policy("2026", **changes))


def test_cannot_fork_a_published_chain():
    docs = publish((policy(),), policy("2026"))
    new = policy("2027", effective_from=date(2027, 1, 1))
    with pytest.raises(ValueError):
        publish(
            docs,
            policy(
                "2027", effective_from=date(2027, 1, 1), supersedes=docs[0].document_id
            ),
        )
    complete = publish(docs, new)
    assert eligible(complete, GUEST, plan(), TODAY) == (complete[1],)
    assert eligible(complete, GUEST, plan(as_of=date(2027, 1, 1)), TODAY) == (
        complete[2],
    )


def test_region_and_applicant_fallback_are_resolved_per_date_and_service():
    city = policy(region="", applicable_object="不限")
    local = policy("2026", document_family_id="local")
    other = policy("library", service_item="阅览证挂失", region="市级")
    docs = city, local, other
    assert eligible(docs, GUEST, plan(), TODAY) == (local,)
    assert eligible(docs, GUEST, plan(region="市级"), TODAY) == (city,)
    assert eligible(docs, GUEST, plan(applicable_object="企业"), TODAY) == (city,)
    assert eligible(docs, GUEST, plan(region="云溪区"), TODAY) == (city,)
    assert eligible(docs, GUEST, plan(compare_dates=(LAST, SWITCH)), TODAY) == (
        city,
        local,
    )
    assert eligible(docs, GUEST, plan(service_item=""), TODAY) == (local, other)


def test_explicit_multi_scope_does_not_admit_a_third_region_or_applicant():
    east = policy()
    west = policy("west", region="云溪区")
    south = policy("south", region="杉浦县")
    family = policy("family", applicable_object="家庭")
    docs = east, west, south, family
    areas = plan(region="", entities={"region": ("石桥区", "云溪区")})
    applicants = plan(
        applicable_object="", entities={"applicable_object": ("家庭", "社会组织")}
    )
    assert eligible(docs, GUEST, areas, TODAY) == (east, west)
    assert eligible(docs, GUEST, applicants, TODAY) == (east, family)
    assert disposition(docs, GUEST, areas, TODAY) is None


def test_conflict_requires_concurrent_visible_sources_in_the_same_scope():
    first = policy()
    other = policy(
        "notice", document_family_id="notice", document_number="岚函〔2026〕2号"
    )
    docs = first, other
    assert disposition(docs, GUEST, plan(), TODAY) == "CONFLICT"
    assert eligible(docs, GUEST, plan(), TODAY) == ()
    assert disposition(docs, GUEST, plan(as_of=FIRST), TODAY) is None
    assert eligible(docs, GUEST, plan(document_ids=(first.document_id,)), TODAY) == (
        first,
    )


def staff(**changes):
    fields = {
        "user_id": "alice",
        "roles": ("staff",),
        "regions": ("石桥区",),
        "departments": ("公共服务处",),
    }
    return Principal(**(fields | changes))


def internal(**changes):
    return policy(
        **(
            {
                "visibility": "restricted",
                "roles": ("staff",),
                "departments": ("公共服务处",),
                "owner": "editor",
            }
            | changes
        )
    )


@pytest.mark.parametrize(
    "principal",
    [
        GUEST,
        staff(user_id="anonymous"),
        staff(roles=()),
        staff(roles=("viewer",)),
        staff(roles=("admin",)),
        staff(regions=()),
        staff(regions=("云溪区",)),
        staff(departments=()),
        staff(departments=("财务处",)),
        staff(user_id="editor", regions=("云溪区",)),
        staff(user_id="editor", departments=()),
    ],
)
def test_denied_read_also_hides_policy_history_and_disposition(principal):
    d = internal(status="EXPIRED", effective_to=LAST)
    assert visible(policy(), principal)
    assert not visible(d, principal)
    assert eligible((d,), principal, plan(as_of=LAST), TODAY) == ()
    assert disposition((d,), principal, plan(), TODAY) is None


def test_staff_and_owner_are_separate_grants_with_the_same_scope_boundaries():
    assert visible(internal(), staff())
    assert visible(internal(), staff(user_id="editor", roles=()))
    assert not visible(internal(roles=()), staff())
    assert visible(internal(roles=()), staff(user_id="editor", roles=()))
    assert not visible(internal(owner="anonymous"), GUEST)
    assert not visible(internal(roles=(" ",)), staff(roles=("staff", " ")))
    assert not visible(internal(departments=("",)), staff(departments=("",)))


def test_unreadable_successor_cannot_reveal_itself_through_filter_or_disposition():
    first = policy()
    restricted = policy(
        "2026", supersedes=first.document_id, visibility="restricted", roles=("staff",)
    )
    docs = first, restricted
    assert eligible(docs, GUEST, plan(), TODAY) == (first,)
    assert disposition(docs, GUEST, plan(), TODAY) is None
    only_hidden = plan(document_ids=(restricted.document_id,))
    assert eligible(docs, GUEST, only_hidden, TODAY) == ()
    assert disposition(docs, GUEST, only_hidden, TODAY) is None


@pytest.mark.parametrize("role", ["admin", "publisher"])
def test_publish_permission_requires_read_permission_and_exact_scope_even_for_public_material(
    role,
):
    actor = staff(roles=(role, "staff"))
    assert can_publish(policy(), actor)
    assert can_publish(internal(), actor)
    assert not can_publish(internal(), staff(roles=(role,)))
    assert not can_publish(policy(), staff())
    assert not can_publish(policy(), staff(user_id="anonymous", roles=(role,)))
    assert not can_publish(policy(), staff(roles=(role,), regions=()))
    assert not can_publish(policy(region="云溪区"), actor)
    assert not can_publish(policy(departments=("财务处",)), actor)
    assert not can_publish(policy(region=""), actor)
    assert can_publish(policy(region=""), staff(roles=(role,), regions=("市级",)))


def test_unrelated_conflict_must_not_close_unscoped_search():
    docs = (
        policy(),
        policy("second", document_family_id="second"),
        policy("other", service_item="阅览证挂失", document_family_id="other"),
    )
    unscoped = plan(region="", service_item="", applicable_object="")
    assert disposition(docs, GUEST, unscoped, TODAY) is None
    assert eligible(docs, GUEST, unscoped, TODAY) == docs
    assert eligible(docs, GUEST, plan(service_item="阅览证挂失"), TODAY) == (docs[-1],)


def test_no_role_grant_and_no_owner_deny_restricted_access_by_default():
    assert not visible(internal(roles=(), owner=None), staff())


def test_pending_confirmation_cannot_change_the_record_or_rewrite_history():
    pending = policy("2026", status="PENDING_REVIEW")
    with pytest.raises(ValueError):
        publish((policy(), pending), policy("2026", effective_from=date(2025, 6, 1)))
    with pytest.raises(ValueError):
        publish((policy(), pending), policy("2026", title="另一份材料"))


def test_replacement_never_assigns_a_missing_repeal_date_or_extends_a_lapsed_policy():
    prior = policy(status="DEPRECATED")
    saved = publish((prior,), policy("2026"))
    assert eligible(saved, GUEST, plan(as_of=LAST), TODAY) == ()
    assert eligible(saved, GUEST, plan(), TODAY) == (saved[-1],)


def test_one_upload_cannot_reuse_an_id_and_another_versions_hash():
    saved = publish((policy(),), policy("2026"))
    with pytest.raises(ValueError):
        publish(saved, policy(document_id="renewal-2026"))


def test_a_renumbered_successor_can_start_the_day_after_leap_day():
    old = policy(effective_from=date(2023, 11, 1))
    new = policy(
        "renumbered",
        document_number="岚便〔2024〕19号",
        supersedes=old.document_id,
        effective_from=date(2024, 3, 1),
    )
    docs = publish((old,), new)
    assert docs[0].effective_to == date(2024, 2, 29)
    assert eligible(docs, GUEST, plan(as_of=date(2024, 2, 29)), TODAY) == (docs[0],)
    assert eligible(docs, GUEST, plan(as_of=date(2024, 3, 1)), TODAY) == (new,)


@pytest.mark.parametrize(
    "scope",
    [
        {"document_family_id": "another-series"},
        {"region": "杉浦县"},
        {"applicable_object": "家庭"},
        {"service_item": "阅读室场地申请"},
        {"visibility": "restricted", "roles": ("staff",)},
    ],
)
def test_equal_numbers_do_not_infer_replacements_across_scopes(scope):
    first = policy()
    unrelated = policy("separate", **scope)
    assert publish((first,), unrelated) == (first, unrelated)


@pytest.mark.parametrize(
    "changes",
    [
        {"visibility": "public"},
        {"visibility": "public", "document_number": "岚便〔2026〕9号"},
        {"visibility": "public", "status": "PENDING_REVIEW"},
        {"roles": ("staff", "publisher")},
        {"departments": ()},
        {"departments": ("公共服务处", "财务处")},
        {"owner": "new-editor"},
    ],
)
def test_implicit_revision_cannot_widen_restricted_access(changes):
    prior = internal()
    revision = internal(version="2026", source_hash=prior.source_hash, **changes)
    with pytest.raises(ValueError):
        publish((prior,), revision)


def test_reuploading_restricted_content_with_public_defaults_cannot_expose_it():
    prior = internal(owner=None)
    revision = policy("2026", source_hash=prior.source_hash)
    with pytest.raises(ValueError):
        publish((prior,), revision)


def test_restricted_revision_preserves_access_and_separate_business_scopes():
    prior = internal()
    revision = internal(version="2026")
    saved = publish((prior,), revision)
    assert saved[1].supersedes == prior.document_id
    assert publish(saved, revision) == saved
    assert eligible(saved, staff(), plan(), TODAY) == (saved[1],)
    assert eligible(saved, GUEST, plan(), TODAY) == ()
    for field in ({"region": "云溪区"}, {"applicable_object": "家庭"}):
        separate = policy("2026", **field)
        assert publish((prior,), separate) == (prior, separate)


def test_approval_of_a_pending_revision_does_not_erase_an_intervening_publication():
    initial = policy()
    draft = policy("draft", status="PENDING_REVIEW", supersedes=initial.document_id)
    staged = publish((initial,), draft)
    revised = publish(staged, policy("2026"))
    with pytest.raises(ValueError):
        publish(revised, policy("draft", supersedes=initial.document_id))
    assert eligible(revised, GUEST, plan(), TODAY) == (revised[-1],)


def test_city_staff_must_have_explicit_city_scope_for_unlabelled_restricted_material():
    d = internal(region="")
    assert visible(d, staff(regions=("市级",)))
    assert not visible(d, staff(regions=("",)))
    assert not visible(d, staff(regions=("*",)))
    assert not visible(d, staff())


def test_expired_part_of_a_comparison_is_not_supported_by_a_different_area():
    current = policy()
    retired = policy("retired", region="云溪区", status="EXPIRED", effective_to=SWITCH)
    query = plan(region="", entities={"region": ("石桥区", "云溪区")})
    assert disposition((current, retired), GUEST, query, TODAY) == "REPEALED"
    assert disposition((current, retired), GUEST, query, SWITCH) is None
