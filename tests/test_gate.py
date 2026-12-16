"""The approval gate tests of PLAN.md section 3.1. Test 10 is in test_gate_property.py."""

import sqlite3

import pytest

from shilpsaathi.gate.content import (
    ARTISAN_STATED,
    Claim,
    CompCitation,
    ListingContent,
)
from shilpsaathi.gate.service import GateError, Outcome, Refusal, State
from shilpsaathi.guard import Report

from gate_helpers import (
    ARTISAN,
    CONTENT,
    OTHER_ARTISAN,
    STRANGER,
    TTL_SECONDS,
    Clock,
    changed,
    make_gate,
    pending,
    raw_publish,
    raw_query,
    resend,
)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def db(tmp_path):
    return tmp_path / "gate.db"


@pytest.fixture
def gate(db, clock):
    return make_gate(db, clock)


def approvals(db):
    return raw_query(db, "SELECT * FROM approval ORDER BY id")


def assert_nothing_published(gate, db, listing_id):
    assert gate.published_content(listing_id) is None
    assert raw_query(db, "SELECT * FROM published") == []


def test_the_happy_path_walks_every_state_and_publishes_the_approved_content(gate):
    version = gate.draft(ARTISAN, CONTENT)
    assert gate.state(version.version_id) == State.DRAFTED
    gate.check(version.version_id)
    assert gate.state(version.version_id) == State.CHECKED
    buttons = gate.send_for_approval(version.version_id)
    assert gate.state(version.version_id) == State.PENDING
    tap = gate.tap(buttons.approve, ARTISAN)
    assert tap.outcome == Outcome.APPROVED
    assert gate.state(version.version_id) == State.APPROVED
    assert gate.published_content(version.listing_id) is None  # approved is not yet public

    gate.commit(version.version_id, tap.approval_id)

    assert gate.state(version.version_id) == State.COMMITTED
    assert gate.published_content(version.listing_id) == CONTENT


def test_a_failed_check_blocks_the_listing_from_being_sent(db):
    gate = make_gate(db, guard=lambda content, evidence: Report(False, ("planted",)))
    version = gate.draft(ARTISAN, CONTENT)

    gate.check(version.version_id)

    assert gate.state(version.version_id) == State.BLOCKED
    with pytest.raises(GateError):
        gate.send_for_approval(version.version_id)


def test_an_unchecked_draft_cannot_be_sent_for_approval(gate):
    version = gate.draft(ARTISAN, CONTENT)

    with pytest.raises(GateError):
        gate.send_for_approval(version.version_id)


@pytest.mark.parametrize(
    "bad",
    [
        {"price_low_inr": 600},  # above the high end
        {"price_low_inr": -1},
        {"price_low_inr": 400.5},
        {"price_high_inr": "550"},
        {"maker_name": "  "},
        {"title": ""},
        {"story": None},
    ],
)
def test_invalid_listing_content_cannot_be_built(bad):
    with pytest.raises(ValueError):
        changed(**bad)


# 1. A commit without an Approved record is rejected.


@pytest.mark.parametrize("stage", ["drafted", "checked", "pending"])
def test_1_commit_without_an_approval_is_rejected(gate, db, stage):
    version = gate.draft(ARTISAN, CONTENT)
    if stage != "drafted":
        gate.check(version.version_id)
    if stage == "pending":
        gate.send_for_approval(version.version_id)

    for approval_id in (None, 1):
        with pytest.raises(GateError):
            gate.commit(version.version_id, approval_id)

    assert_nothing_published(gate, db, version.listing_id)


def test_1_a_rejection_record_cannot_commit(gate, db):
    version, buttons = pending(gate)
    tap = gate.tap(buttons.reject, ARTISAN)
    assert tap.outcome == Outcome.REJECTED
    assert gate.state(version.version_id) == State.REJECTED

    with pytest.raises(GateError):
        gate.commit(version.version_id, tap.approval_id)

    assert_nothing_published(gate, db, version.listing_id)


# 2. Only the artisan's own Telegram user ID can approve.


@pytest.mark.parametrize("intruder", [OTHER_ARTISAN, STRANGER])
@pytest.mark.parametrize("button", ["approve", "reject"])
def test_2_only_the_owner_can_decide(gate, db, intruder, button):
    version, buttons = pending(gate)
    pending(gate, artisan=OTHER_ARTISAN)  # the intruder owns a listing of their own

    tap = gate.tap(getattr(buttons, button), intruder)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.NOT_OWNER)
    assert approvals(db) == []
    assert gate.state(version.version_id) == State.PENDING
    # The refused tap did not use up the owner's button.
    assert gate.tap(buttons.approve, ARTISAN).outcome == Outcome.APPROVED


def test_2_only_the_owner_can_edit(gate):
    version, _ = pending(gate)

    with pytest.raises(GateError):
        gate.edit(version.listing_id, OTHER_ARTISAN, changed(price_low_inr=1))


def test_2_the_database_refuses_an_approval_naming_someone_else(gate, db):
    version, buttons = pending(gate)

    with pytest.raises(sqlite3.IntegrityError, match="approval refused"):
        raw_query(
            db,
            "INSERT INTO approval (version_id, content_snapshot, content_hash, decision, "
            "decided_by, button_token, decided_at) SELECT id, content, content_hash, "
            "'approved', ?, ?, 0 FROM listing_version WHERE id = ?",
            (OTHER_ARTISAN, buttons.approve, version.version_id),
        )


# 3. Forged or replayed button data is rejected.


def test_3_button_data_is_opaque_short_and_unique(gate):
    _, first = pending(gate)
    _, second = pending(gate)
    tokens = [first.approve, first.reject, second.approve, second.reject]

    assert len(set(tokens)) == 4
    for token in tokens:
        assert 20 <= len(token.encode()) <= 64
        assert "approve" not in token and "basket" not in token


@pytest.mark.parametrize("forged", ["", "approve", "approve:1", "1", "A" * 22, "' OR 1=1 --"])
def test_3_forged_button_data_is_refused(gate, db, forged):
    version, _ = pending(gate)

    tap = gate.tap(forged, ARTISAN)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.UNKNOWN_BUTTON)
    assert approvals(db) == []
    assert gate.state(version.version_id) == State.PENDING


def test_3_a_button_for_an_old_version_is_refused(gate, db):
    version, old = pending(gate)
    new_version, _ = resend(gate, version.listing_id, changed(price_low_inr=450))

    for token in (old.approve, old.reject):
        tap = gate.tap(token, ARTISAN)
        assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.SUPERSEDED)

    assert approvals(db) == []
    assert gate.state(version.version_id) == State.EDITED
    assert gate.state(new_version.version_id) == State.PENDING


def test_3_replaying_approve_after_a_reject_is_refused(gate, db):
    version, buttons = pending(gate)
    gate.tap(buttons.reject, ARTISAN)

    for token in (buttons.approve, buttons.reject):
        tap = gate.tap(token, ARTISAN)
        assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.ALREADY_DECIDED)

    assert len(approvals(db)) == 1
    assert gate.state(version.version_id) == State.REJECTED


def test_3_reject_after_approve_is_refused(gate, db):
    version, buttons = pending(gate)
    gate.tap(buttons.approve, ARTISAN)

    tap = gate.tap(buttons.reject, ARTISAN)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.ALREADY_DECIDED)
    assert len(approvals(db)) == 1
    assert gate.state(version.version_id) == State.APPROVED


def test_3_replaying_an_old_approve_after_an_edit_is_refused(gate, db):
    version, buttons = pending(gate)
    gate.tap(buttons.approve, ARTISAN)
    gate.edit(version.listing_id, ARTISAN, changed(story="A different story."))

    tap = gate.tap(buttons.approve, ARTISAN)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.SUPERSEDED)
    assert len(approvals(db)) == 1


# 4. An approval for version N cannot publish version N+1.


def test_4_approval_for_version_n_cannot_publish_version_n_plus_1(gate, db):
    first, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)
    second, _ = resend(gate, first.listing_id, changed(price_high_inr=9999))
    assert second.version == first.version + 1
    assert second.content_hash != first.content_hash

    with pytest.raises(GateError, match="content hash mismatch"):
        gate.commit(second.version_id, tap.approval_id)
    with pytest.raises(GateError, match="newer version"):
        gate.commit(first.version_id, tap.approval_id)
    for content_hash in (first.content_hash, second.content_hash):
        with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
            raw_publish(db, first.listing_id, second.version_id, tap.approval_id, content_hash)

    assert_nothing_published(gate, db, first.listing_id)


def test_4_the_hash_covers_every_field_of_the_content(gate):
    edits = dict(
        maker_name="X", title="X", story="X", price_low_inr=1, price_high_inr=9999,
        claims=(Claim("X", ARTISAN_STATED, "X"),),
        comps=(CompCitation(1, "https://example.com/a", "2026-01-02", "https://example.com/b"),),
        photos=("a" * 64,), price_confidence="low",
    )
    assert set(edits) == set(ListingContent.__dataclass_fields__)
    base = gate.draft(ARTISAN, CONTENT)

    hashes = {gate.draft(ARTISAN, changed(**{k: v})).content_hash for k, v in edits.items()}

    assert len(hashes) == len(edits) and base.content_hash not in hashes


def test_4_an_identical_version_still_needs_its_own_approval(gate, db):
    first, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)
    second, _ = resend(gate, first.listing_id, CONTENT)

    with pytest.raises(GateError):
        gate.commit(second.version_id, tap.approval_id)
    with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
        raw_publish(db, first.listing_id, second.version_id, tap.approval_id, first.content_hash)


# 5. Expired never becomes Approved.


@pytest.mark.parametrize("button", ["approve", "reject"])
def test_5_a_tap_at_or_after_the_deadline_expires_the_request(gate, db, clock, button):
    version, buttons = pending(gate)
    clock.now += TTL_SECONDS

    tap = gate.tap(getattr(buttons, button), ARTISAN)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.EXPIRED)
    assert gate.state(version.version_id) == State.EXPIRED
    assert approvals(db) == []


def test_5_a_tap_just_before_the_deadline_is_accepted(gate, clock):
    _, buttons = pending(gate)
    clock.now += TTL_SECONDS - 1

    assert gate.tap(buttons.approve, ARTISAN).outcome == Outcome.APPROVED


def test_5_expired_stays_expired_even_if_the_clock_goes_back(gate, db, clock):
    version, buttons = pending(gate)
    start = clock.now
    clock.now += TTL_SECONDS + 1
    gate.tap(buttons.approve, ARTISAN)
    clock.now = start

    tap = gate.tap(buttons.approve, ARTISAN)

    assert (tap.outcome, tap.refusal) == (Outcome.REFUSED, Refusal.EXPIRED)
    with pytest.raises(GateError):
        gate.send_for_approval(version.version_id)
    with pytest.raises(GateError):
        gate.commit(version.version_id, None)
    assert approvals(db) == []


@pytest.mark.parametrize("target", ["drafted", "checked", "pending", "approved", "committed"])
def test_5_the_database_keeps_an_expired_request_expired(gate, db, clock, target):
    version, buttons = pending(gate)
    clock.now += TTL_SECONDS
    gate.tap(buttons.approve, ARTISAN)

    with pytest.raises(sqlite3.IntegrityError, match="state change refused"):
        raw_query(
            db, "UPDATE review SET state = ? WHERE version_id = ?", (target, version.version_id)
        )


def test_5_the_database_refuses_a_late_approval_record(gate, db, clock):
    version, buttons = pending(gate)

    with pytest.raises(sqlite3.IntegrityError, match="approval refused"):
        raw_query(
            db,
            "INSERT INTO approval (version_id, content_snapshot, content_hash, decision, "
            "decided_by, button_token, decided_at) SELECT id, content, content_hash, "
            "'approved', ?, ?, ? FROM listing_version WHERE id = ?",
            (ARTISAN, buttons.approve, clock.now + TTL_SECONDS, version.version_id),
        )


# 6. Any edit after approval starts a new approval cycle.


@pytest.mark.parametrize(
    "edit", [{"price_low_inr": 420}, {"price_high_inr": 600}, {"story": "New story."}]
)
@pytest.mark.parametrize("already_published", [False, True])
def test_6_an_edit_after_approval_needs_a_fresh_approval(gate, edit, already_published):
    first, buttons = pending(gate)
    old_tap = gate.tap(buttons.approve, ARTISAN)
    if already_published:
        gate.commit(first.version_id, old_tap.approval_id)
    before = gate.published_content(first.listing_id)

    second = gate.edit(first.listing_id, ARTISAN, changed(**edit))

    assert gate.state(second.version_id) == State.DRAFTED
    with pytest.raises(GateError):
        gate.commit(second.version_id, old_tap.approval_id)
    assert gate.published_content(first.listing_id) == before

    gate.check(second.version_id)
    new_buttons = gate.send_for_approval(second.version_id)
    # The page keeps the old approved version while the new one waits.
    assert gate.published_content(first.listing_id) == before
    new_tap = gate.tap(new_buttons.approve, ARTISAN)
    gate.commit(second.version_id, new_tap.approval_id)

    assert gate.published_content(first.listing_id) == changed(**edit)


def test_6_rejecting_an_edit_keeps_the_old_published_version(gate):
    first, buttons = pending(gate)
    gate.commit(first.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)
    _, new_buttons = resend(gate, first.listing_id, changed(price_low_inr=1))

    gate.tap(new_buttons.reject, ARTISAN)

    assert gate.published_content(first.listing_id) == CONTENT


# 7. A double tap on Approve is idempotent.


@pytest.mark.parametrize("commit_between", [False, True])
def test_7_a_double_tap_on_approve_adds_nothing(gate, db, clock, commit_between):
    version, buttons = pending(gate)
    first = gate.tap(buttons.approve, ARTISAN)
    if commit_between:
        gate.commit(version.version_id, first.approval_id)
    records, state = approvals(db), gate.state(version.version_id)
    clock.now += TTL_SECONDS * 2  # a late repeat is still only a repeat

    second = gate.tap(buttons.approve, ARTISAN)

    assert second.outcome == Outcome.ALREADY_APPROVED
    assert second.approval_id == first.approval_id
    assert approvals(db) == records
    assert gate.state(version.version_id) == state


def test_7_committing_twice_publishes_once(gate, db):
    version, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)

    gate.commit(version.version_id, tap.approval_id)
    gate.commit(version.version_id, tap.approval_id)

    assert len(raw_query(db, "SELECT * FROM published")) == 1


# 8. Records are append-only.


@pytest.fixture
def committed(gate):
    version, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)
    gate.commit(version.version_id, tap.approval_id)
    return version


@pytest.mark.parametrize(
    "table", ["approval", "published", "listing", "listing_version", "button", "audit_event"]
)
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE {table} SET rowid = rowid",
        "UPDATE OR REPLACE {table} SET rowid = rowid",
        "DELETE FROM {table}",
        # REPLACE deletes the old row without firing delete triggers by default.
        "INSERT OR REPLACE INTO {table} SELECT * FROM {table}",
        "REPLACE INTO {table} SELECT * FROM {table}",
    ],
)
def test_8_records_cannot_be_changed_or_removed(db, committed, table, sql):
    before = raw_query(db, f"SELECT * FROM {table}")
    assert before

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw_query(db, sql.format(table=table))

    assert raw_query(db, f"SELECT * FROM {table}") == before


@pytest.mark.parametrize(
    "replaced_key", ["id", "version_id", "button_token"]
)
def test_8_replace_cannot_overwrite_an_approval_through_any_unique_key(db, committed, replaced_key):
    columns = ["id", "version_id", "button_token"]
    values = [c if c == replaced_key else {"id": "999", "version_id": "999",
              "button_token": "'other'"}[c] for c in columns]
    before = raw_query(db, "SELECT * FROM approval")

    with pytest.raises(sqlite3.IntegrityError, match="append-only|approval refused"):
        raw_query(
            db,
            f"INSERT OR REPLACE INTO approval ({', '.join(columns)}, content_snapshot, "
            "content_hash, decision, decided_by, decided_at) "
            f"SELECT {', '.join(values)}, 'forged', content_hash, 'approved', decided_by, "
            "decided_at FROM approval",
        )

    assert raw_query(db, "SELECT * FROM approval") == before


@pytest.mark.parametrize(
    "sql", ["DELETE FROM review", "INSERT OR REPLACE INTO review SELECT * FROM review"]
)
def test_8_a_review_row_cannot_be_reset_by_replacing_it(db, committed, sql):
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw_query(db, sql)


def test_8_the_triggers_hold_on_the_gates_own_connection(gate, committed):
    from sqlalchemy import exc, text

    with pytest.raises(exc.IntegrityError, match="append-only"):
        with gate.engine.begin() as connection:
            connection.execute(text("DELETE FROM approval"))


# 9. A direct insert into the published table fails without a matching approval.


def test_9_direct_publish_with_no_approval_fails(gate, db):
    version, _ = pending(gate)

    for approval_id in (None, 1, 999):
        with pytest.raises(sqlite3.IntegrityError, match="publish refused|NOT NULL"):
            raw_publish(db, version.listing_id, version.version_id, approval_id,
                        version.content_hash)

    assert_nothing_published(gate, db, version.listing_id)


def test_9_direct_publish_backed_by_a_rejection_fails(gate, db):
    version, buttons = pending(gate)
    tap = gate.tap(buttons.reject, ARTISAN)

    with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
        raw_publish(db, version.listing_id, version.version_id, tap.approval_id,
                    version.content_hash)


@pytest.mark.parametrize("verb", ["INSERT", "INSERT OR REPLACE", "INSERT OR IGNORE"])
def test_9_direct_publish_borrowing_another_listings_approval_fails(gate, db, verb):
    approved, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)
    victim, _ = pending(gate)  # identical content, so an identical hash
    assert victim.content_hash == approved.content_hash

    with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
        raw_publish(db, victim.listing_id, victim.version_id, tap.approval_id,
                    victim.content_hash, verb)


@pytest.mark.parametrize("wrong", ["hash", "listing"])
def test_9_every_part_of_a_direct_publish_must_match(gate, db, wrong):
    version, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)
    other = gate.draft(ARTISAN, changed(title="Other"))
    content_hash = other.content_hash if wrong == "hash" else version.content_hash
    listing_id = other.listing_id if wrong == "listing" else version.listing_id

    with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
        raw_publish(db, listing_id, version.version_id, tap.approval_id, content_hash)


def test_9_control_the_same_direct_insert_works_with_a_matching_approval(gate, db):
    """Shows that the failures above come from the rule, not from a broken statement."""
    version, buttons = pending(gate)
    tap = gate.tap(buttons.approve, ARTISAN)

    raw_publish(db, version.listing_id, version.version_id, tap.approval_id, version.content_hash)

    assert gate.published_content(version.listing_id) == CONTENT


def test_state_survives_reopening_the_database(db, clock):
    version, buttons = pending(make_gate(db, clock))

    reopened = make_gate(db, clock)

    assert reopened.tap(buttons.approve, ARTISAN).outcome == Outcome.APPROVED


def test_every_decision_and_refusal_is_audited_without_button_data(gate, db):
    version, buttons = pending(gate)
    gate.tap(buttons.approve, STRANGER)
    tap = gate.tap(buttons.approve, ARTISAN)
    gate.commit(version.version_id, tap.approval_id)

    events = raw_query(db, "SELECT actor, action FROM audit_event ORDER BY id")

    assert [action for _, action in events] == [
        "drafted", "checked", "pending", "refused:not_owner", "approved", "committed",
    ]
    assert events[3][0] == str(STRANGER)
    assert buttons.approve not in str(raw_query(db, "SELECT * FROM audit_event"))


# Direct inserts that isolate single database rules.


def raw_approve(db, version_id, token, *, snapshot="content", decision="approved"):
    raw_query(
        db,
        "INSERT INTO approval (version_id, content_snapshot, content_hash, decision, "
        f"decided_by, button_token, decided_at) SELECT id, {snapshot}, content_hash, "
        "?, ?, ?, 0 FROM listing_version WHERE id = ?",
        (decision, ARTISAN, token, version_id),
    )


def test_5_a_backdated_approval_cannot_revive_an_expired_request(gate, db, clock):
    version, buttons = pending(gate)
    clock.now += TTL_SECONDS
    gate.tap(buttons.approve, ARTISAN)

    with pytest.raises(sqlite3.IntegrityError, match="approval refused"):
        raw_approve(db, version.version_id, buttons.approve)  # decided_at 0 is "in time"


def test_8_an_approval_cannot_record_content_other_than_the_versions(gate, db):
    version, buttons = pending(gate)

    with pytest.raises(sqlite3.IntegrityError, match="approval refused"):
        raw_approve(db, version.version_id, buttons.approve, snapshot="'something else'")


def test_3_the_database_refuses_an_approval_through_the_reject_button(gate, db):
    version, buttons = pending(gate)

    with pytest.raises(sqlite3.IntegrityError, match="approval refused"):
        raw_approve(db, version.version_id, buttons.reject)


def test_4_an_approval_cannot_publish_an_older_identical_version(gate, db):
    first, _ = pending(gate)
    second, buttons = resend(gate, first.listing_id, CONTENT)
    tap = gate.tap(buttons.approve, ARTISAN)

    with pytest.raises(sqlite3.IntegrityError, match="publish refused"):
        raw_publish(db, first.listing_id, first.version_id, tap.approval_id, first.content_hash)
