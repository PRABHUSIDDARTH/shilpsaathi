"""The Faithfulness Guard inside the gate: stored evidence, the guard trace and the audit view."""

import sqlite3
from dataclasses import replace

import pytest

from shilpsaathi.gate.content import ARTISAN_STATED, IMAGE_OBSERVED, Claim
from shilpsaathi.gate.service import GateError, Outcome, Refusal, State
from shilpsaathi.guard import Evidence, Report

from gate_helpers import (
    ARTISAN, CONTENT, STRANGER, TTL_SECONDS, Clock, changed, make_gate, raw_query,
)

# Synthetic test listing: not a real artisan or a real transcript.
CLAIMS = (
    Claim("I weave these at home.", ARTISAN_STATED, "weave these at home"),
    Claim("The basket is round.", IMAGE_OBSERVED, "round basket"),
)
TRACED = changed(story="I weave these at home. The basket is round.", claims=CLAIMS,
                 price_confidence="low")
EVIDENCE = Evidence("Naan veettil... I weave these at home, every day.", ("round basket",))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def db(tmp_path):
    return tmp_path / "gate.db"


@pytest.fixture
def gate(db, clock):
    return make_gate(db, clock)


def test_a_traced_listing_passes_with_its_evidence(gate):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)

    assert gate.check(version.version_id) == State.CHECKED
    assert gate.findings(version.version_id) == ()


def test_an_untraced_claim_is_blocked_and_its_findings_are_kept(gate):
    planted = replace(TRACED, claims=(CLAIMS[0], Claim("The basket is round.", IMAGE_OBSERVED,
                                                       "square basket")))
    version = gate.draft(ARTISAN, planted, EVIDENCE)

    assert gate.check(version.version_id) == State.BLOCKED
    assert gate.findings(version.version_id) == (
        "claim 2 evidence must equal a confirmed attribute",)
    with pytest.raises(GateError):
        gate.send_for_approval(version.version_id)


def test_a_priced_listing_without_evidence_is_blocked(gate):
    version = gate.draft(ARTISAN, TRACED)

    assert gate.check(version.version_id) == State.BLOCKED
    assert gate.findings(version.version_id)


@pytest.mark.parametrize("confidence", ["low", "ok"])
def test_no_evidence_blocks_even_a_lenient_guard(db, clock, confidence):
    gate = make_gate(db, clock, guard=lambda content, evidence: Report(True, ()))
    version = gate.draft(ARTISAN, changed(price_confidence=confidence))

    assert gate.check(version.version_id) == State.BLOCKED


def test_the_demo_listing_still_passes(gate):
    version = gate.draft(ARTISAN, CONTENT)

    assert gate.check(version.version_id) == State.CHECKED
    assert gate.findings(version.version_id) == ()


def test_demo_content_with_claims_but_no_evidence_is_blocked(gate):
    version = gate.draft(ARTISAN, replace(TRACED, price_confidence="demo"))

    assert gate.check(version.version_id) == State.BLOCKED


def test_demo_content_with_evidence_is_checked_like_any_other(gate):
    # The demo story is not one of the claims, so the guard blocks it.
    version = gate.draft(ARTISAN, CONTENT, Evidence("I weave these at home."))

    assert gate.check(version.version_id) == State.BLOCKED
    assert any("story" in finding for finding in gate.findings(version.version_id))


def test_an_edit_carries_its_own_evidence(gate, db):
    first = gate.draft(ARTISAN, TRACED, EVIDENCE)
    gate.check(first.version_id)
    gate.send_for_approval(first.version_id)
    longer = Evidence(EVIDENCE.transcript + " It is new work.", EVIDENCE.confirmed_attributes)

    second = gate.edit(first.listing_id, ARTISAN, TRACED, longer)

    assert gate.check(second.version_id) == State.CHECKED
    rows = raw_query(db, "SELECT version_id, transcript FROM evidence ORDER BY version_id")
    assert rows == [(first.version_id, EVIDENCE.transcript), (second.version_id, longer.transcript)]


def test_findings_before_a_check_are_none(gate):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)

    assert gate.findings(version.version_id) is None


def test_the_guard_trace_records_the_outcome(gate, db, clock):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    gate.check(version.version_id)

    assert raw_query(db, "SELECT version_id, passed, findings, at FROM guard_trace") == [
        (version.version_id, 1, "[]", clock.now)
    ]


def test_the_audit_lists_every_event_of_the_listing(gate, clock):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    gate.check(version.version_id)
    buttons = gate.send_for_approval(version.version_id)
    gate.tap(buttons.approve, STRANGER)
    clock.now += 5
    tap = gate.tap(buttons.approve, ARTISAN)
    gate.commit(version.version_id, tap.approval_id)
    gate.draft(ARTISAN, CONTENT)  # another listing stays out

    events = gate.audit(version.listing_id)

    assert [(e.actor, e.action, e.version) for e in events] == [
        (str(ARTISAN), "drafted", 1),
        ("gate", "checked", 1),
        ("gate", "pending", 1),
        (str(STRANGER), "refused:not_owner", 1),
        (str(ARTISAN), "approved", 1),
        ("gate", "committed", 1),
    ]
    assert events[-1].at == clock.now


@pytest.mark.parametrize("table", ["evidence", "guard_trace"])
@pytest.mark.parametrize("sql", [
    "UPDATE {table} SET rowid = rowid",
    "UPDATE OR REPLACE {table} SET rowid = rowid",
    "DELETE FROM {table}",
    "INSERT OR REPLACE INTO {table} SELECT * FROM {table}",
    "REPLACE INTO {table} SELECT * FROM {table}",
])
def test_evidence_and_trace_are_append_only(gate, db, table, sql):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    gate.check(version.version_id)
    before = raw_query(db, f"SELECT * FROM {table}")
    assert before

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw_query(db, sql.format(table=table))

    assert raw_query(db, f"SELECT * FROM {table}") == before


def test_a_trace_cannot_be_replaced_through_its_version(gate, db):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    gate.check(version.version_id)

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw_query(db, "INSERT OR REPLACE INTO guard_trace (id, version_id, passed, findings, at) "
                      "VALUES (99, ?, 1, '[]', 0)", (version.version_id,))


@pytest.mark.parametrize("trace", [None, 0])
def test_the_database_refuses_checked_without_a_passing_trace(gate, db, trace):
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    if trace is not None:
        raw_query(db, "INSERT INTO guard_trace (version_id, passed, findings, at) "
                      "VALUES (?, ?, '[]', 0)", (version.version_id, trace))

    with pytest.raises(sqlite3.IntegrityError, match="state change refused: no passing guard"):
        raw_query(db, "UPDATE review SET state = 'checked' WHERE version_id = ?",
                  (version.version_id,))

    assert gate.state(version.version_id) == State.DRAFTED
    with pytest.raises(GateError):
        gate.send_for_approval(version.version_id)


def test_a_passing_trace_of_another_version_does_not_count(gate, db):
    passed = gate.draft(ARTISAN, TRACED, EVIDENCE)
    assert gate.check(passed.version_id) == State.CHECKED
    other = gate.draft(ARTISAN, TRACED, EVIDENCE)

    with pytest.raises(sqlite3.IntegrityError, match="no passing guard"):
        raw_query(db, "UPDATE review SET state = 'checked' WHERE version_id = ?",
                  (other.version_id,))


def test_a_passing_trace_lets_the_database_accept_checked(gate, db):
    # The control: the rule refuses only what lacks a passing trace.
    version = gate.draft(ARTISAN, TRACED, EVIDENCE)
    raw_query(db, "INSERT INTO guard_trace (version_id, passed, findings, at) "
                  "VALUES (?, 1, '[]', 0)", (version.version_id,))

    raw_query(db, "UPDATE review SET state = 'checked' WHERE version_id = ?", (version.version_id,))

    assert gate.state(version.version_id) == State.CHECKED


def test_an_existing_database_gains_the_guard_rule(db, clock):
    make_gate(db, clock)
    raw_query(db, "DROP TRIGGER review_checked_needs_passing_guard")  # as if made before it

    version = make_gate(db, clock).draft(ARTISAN, TRACED, EVIDENCE)

    with pytest.raises(sqlite3.IntegrityError, match="no passing guard"):
        raw_query(db, "UPDATE review SET state = 'checked' WHERE version_id = ?",
                  (version.version_id,))


def test_an_existing_database_gains_the_new_tables(db, clock):
    make_gate(db, clock).draft(ARTISAN, CONTENT)
    raw_query(db, "DROP TABLE evidence")  # as if created before M3

    reopened = make_gate(db, clock)

    version = reopened.draft(ARTISAN, TRACED, EVIDENCE)
    assert reopened.check(version.version_id) == State.CHECKED


# The Edit button: its own opaque token, looked up and owner-checked like the others.


def sent(gate, content=TRACED, evidence=EVIDENCE):
    version = gate.draft(ARTISAN, content, evidence)
    gate.check(version.version_id)
    return version, gate.send_for_approval(version.version_id)


def test_an_edit_tap_is_recorded_and_changes_nothing_else(gate, db):
    version, buttons = sent(gate)

    tap = gate.tap(buttons.edit, ARTISAN)

    assert tap.outcome == Outcome.EDIT_REQUESTED
    assert (tap.listing_id, tap.version_id) == (version.listing_id, version.version_id)
    assert gate.state(version.version_id) == State.PENDING
    assert raw_query(db, "SELECT * FROM approval") == []
    assert gate.audit(version.listing_id)[-1].action == "edit_requested"


def test_edit_tokens_are_opaque_and_distinct(gate):
    _, first = sent(gate)
    _, second = sent(gate)

    tokens = {first.approve, first.reject, first.edit, second.edit}
    assert len(tokens) == 4
    assert all(20 <= len(t.encode()) <= 64 and "edit" not in t for t in (first.edit, second.edit))


def test_an_edit_tap_is_refused_for_strangers_old_decided_and_expired(gate, clock):
    version, buttons = sent(gate)
    assert gate.tap(buttons.edit, STRANGER).refusal == Refusal.NOT_OWNER

    gate.tap(buttons.reject, ARTISAN)
    assert gate.tap(buttons.edit, ARTISAN).refusal == Refusal.ALREADY_DECIDED

    _, later = sent(gate)
    clock.now += TTL_SECONDS
    assert gate.tap(later.edit, ARTISAN).refusal == Refusal.EXPIRED

    _, newest = sent(gate)
    gate.edit(gate.tap(newest.edit, ARTISAN).listing_id, ARTISAN, TRACED, EVIDENCE)
    assert gate.tap(newest.edit, ARTISAN).refusal == Refusal.SUPERSEDED


def test_an_edit_produces_a_new_version_that_needs_its_own_approval(gate):
    version, buttons = sent(gate)
    gate.tap(buttons.edit, ARTISAN)

    second = gate.edit(version.listing_id, ARTISAN, replace(TRACED, title="Round basket"), EVIDENCE)

    assert gate.state(version.version_id) == State.EDITED
    assert gate.tap(buttons.approve, ARTISAN).refusal == Refusal.SUPERSEDED
    gate.check(second.version_id)
    again = gate.send_for_approval(second.version_id)
    tap = gate.tap(again.approve, ARTISAN)
    gate.commit(second.version_id, tap.approval_id)
    assert gate.published_content(version.listing_id).title == "Round basket"


@pytest.mark.parametrize("sql", [
    "UPDATE edit_button SET rowid = rowid",
    "DELETE FROM edit_button",
    "INSERT OR REPLACE INTO edit_button SELECT * FROM edit_button",
])
def test_edit_buttons_are_append_only(gate, db, sql):
    sent(gate)
    before = raw_query(db, "SELECT * FROM edit_button")

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw_query(db, sql)

    assert raw_query(db, "SELECT * FROM edit_button") == before
