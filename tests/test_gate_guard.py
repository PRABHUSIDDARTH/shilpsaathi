"""The Faithfulness Guard inside the gate: stored evidence, the guard trace and the audit view."""

import sqlite3
from dataclasses import replace

import pytest

from shilpsaathi.gate.content import ARTISAN_STATED, IMAGE_OBSERVED, Claim
from shilpsaathi.gate.service import GateError, State
from shilpsaathi.guard import Evidence, Report

from gate_helpers import ARTISAN, CONTENT, STRANGER, Clock, changed, make_gate, raw_query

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
    assert gate.findings(version.version_id) == ("claim 2 evidence must equal a confirmed attribute",)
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
    longer = Evidence(EVIDENCE.transcript + " It is twelve years old work.", EVIDENCE.confirmed_attributes)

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


def test_an_existing_database_gains_the_new_tables(db, clock):
    make_gate(db, clock).draft(ARTISAN, CONTENT)
    raw_query(db, "DROP TABLE evidence")  # as if created before M3

    reopened = make_gate(db, clock)

    version = reopened.draft(ARTISAN, TRACED, EVIDENCE)
    assert reopened.check(version.version_id) == State.CHECKED
