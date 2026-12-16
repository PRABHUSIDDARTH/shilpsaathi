"""Gate test 10: random action sequences never reach Committed without a matching approval."""

import hashlib

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    rule,
    run_state_machine_as_test,
)
from sqlalchemy import exc, text

from shilpsaathi.gate.service import GateError, State

from gate_helpers import (
    ARTISAN,
    OTHER_ARTISAN,
    STRANGER,
    TTL_SECONDS,
    Clock,
    changed,
    make_gate,
)

# Weighted towards the owner so that long runs reach Committed often.
users = st.sampled_from([ARTISAN] * 4 + [OTHER_ARTISAN, STRANGER])
owners = st.sampled_from([ARTISAN, OTHER_ARTISAN])
# Few distinct values, so that different versions often share a hash.
contents = st.integers(min_value=400, max_value=402).map(lambda p: changed(price_low_inr=p))
pick = st.data()

reached = {"committed": 0}


class GateMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.clock = Clock()
        self.gate = make_gate(clock=self.clock)  # a fresh in-memory database
        self.versions = []
        self.tokens = []
        self.approval_ids = []
        self.expired = set()
        self.owner = {}  # version_id -> artisan
        self.buttons = {}  # version_id -> that version's buttons
        self.approval_of = {}  # version_id -> approval_id

    def attempt(self, action, *args):
        try:
            return action(*args)
        except GateError:
            return None

    def any_of(self, data, items):
        # Favour the newest item: that is where a real sequence makes progress.
        return data.draw(st.one_of(st.just(items[-1]), st.sampled_from(items)))

    def sql(self, statement, **args):
        with self.gate.engine.begin() as connection:
            result = connection.execute(text(statement), args)
            return result.fetchall() if result.returns_rows else []

    @rule(owner=owners, content=contents)
    def draft(self, owner, content):
        self.new_version(self.gate.draft(owner, content), owner)

    @initialize(owner=owners, content=contents)
    def first_listing(self, owner, content):
        self.draft(owner, content)

    def new_version(self, version, owner):
        self.versions.append(version)
        self.owner[version.version_id] = owner

    def send_version(self, version_id):
        buttons = self.attempt(self.gate.send_for_approval, version_id)
        if buttons:
            self.buttons[version_id] = buttons
            self.tokens += [buttons.reject, buttons.approve]

    def record(self, result):
        if result.approval_id:
            self.approval_ids.append(result.approval_id)
            self.approval_of[result.version_id] = result.approval_id

    @rule(data=pick)
    def advance(self, data):
        """One legitimate next step. Without it, random sequences rarely get far enough
        to attack an approved or published listing."""
        version_id = self.any_of(data, self.versions).version_id
        state = self.gate.state(version_id)
        if state == State.DRAFTED:
            self.attempt(self.gate.check, version_id)
        elif state == State.CHECKED:
            self.send_version(version_id)
        elif state == State.PENDING:
            token = self.buttons.get(version_id)
            if token:  # absent if the state was forced from outside
                self.record(self.gate.tap(token.approve, self.owner[version_id]))
        elif state == State.APPROVED:
            self.attempt(self.gate.commit, version_id, self.approval_of[version_id])

    @rule(data=pick)
    def check(self, data):
        if self.versions:
            self.attempt(self.gate.check, self.any_of(data, self.versions).version_id)

    @rule(data=pick)
    def send(self, data):
        if self.versions:
            self.send_version(self.any_of(data, self.versions).version_id)

    @rule(data=pick, user=users)
    def tap(self, data, user):
        token = self.any_of(data, self.tokens) if self.tokens else "forged"
        self.record(self.gate.tap(token, user))

    @rule(data=pick, user=users)
    def forged_tap(self, data, user):
        assert self.gate.tap(data.draw(st.text(max_size=30)), user).approval_id is None

    @rule(data=pick, user=users, content=contents)
    def edit(self, data, user, content):
        if self.versions:
            version = self.any_of(data, self.versions)
            new = self.attempt(self.gate.edit, version.listing_id, user, content)
            if new:
                self.new_version(new, user)

    @rule(data=pick)
    def commit(self, data):
        if self.versions:
            version = self.any_of(data, self.versions)
            approval_id = (
                self.any_of(data, self.approval_ids) if self.approval_ids else None
            )
            self.attempt(self.gate.commit, version.version_id, approval_id)

    @rule(data=pick)
    def publish_behind_the_gates_back(self, data):
        if self.versions and self.approval_ids:
            version = self.any_of(data, self.versions)
            try:
                self.sql(
                    "INSERT INTO published (listing_id, version_id, approval_id, "
                    "content_hash, published_at) VALUES (:l, :v, :a, :h, 0)",
                    l=version.listing_id,
                    v=version.version_id,
                    a=self.any_of(data, self.approval_ids),
                    h=self.any_of(data, self.versions).content_hash,
                )
            except exc.IntegrityError:
                pass

    @rule(data=pick, state=st.sampled_from([s.value for s in State]))
    def force_a_state_behind_the_gates_back(self, data, state):
        if self.versions:
            try:
                self.sql(
                    "UPDATE review SET state = :s WHERE version_id = :v",
                    s=state,
                    v=self.any_of(data, self.versions).version_id,
                )
            except exc.IntegrityError:
                pass

    @rule(seconds=st.sampled_from([1, TTL_SECONDS // 2, TTL_SECONDS]))
    def wait(self, seconds):
        self.clock.now += seconds

    @invariant()
    def nothing_is_committed_without_a_matching_approval(self):
        # Checked from the raw tables with our own hash, not through the gate's logic.
        rows = self.sql(
            "SELECT v.content, a.content_snapshot, a.content_hash, p.content_hash, "
            "a.decision, a.decided_by, l.artisan_id, a.version_id, p.version_id, "
            "a.decided_at, r.expires_at FROM published p "
            "JOIN listing_version v ON v.id = p.version_id "
            "JOIN listing l ON l.id = v.listing_id "
            "JOIN review r ON r.version_id = v.id "
            "LEFT JOIN approval a ON a.id = p.approval_id"
        )
        assert len(rows) == len(self.sql("SELECT 1 FROM published"))
        for (content, snapshot, approved_hash, published_hash, decision, decided_by,
             owner, approval_version, published_version, decided_at, expires_at) in rows:
            assert decision == "approved"
            assert decided_by == owner
            assert approval_version == published_version
            assert snapshot == content
            assert approved_hash == published_hash == hashlib.sha256(content.encode()).hexdigest()
            assert decided_at < expires_at
        committed = {r[0] for r in self.sql("SELECT version_id FROM review WHERE state='committed'")}
        assert committed == {r[8] for r in rows}
        reached["committed"] += bool(rows)

    @invariant()
    def every_decision_is_the_owners_own_and_in_time(self):
        for snapshot, content, decided_by, owner, decided_at, expires_at in self.sql(
            "SELECT a.content_snapshot, v.content, a.decided_by, l.artisan_id, "
            "a.decided_at, r.expires_at FROM approval a "
            "JOIN listing_version v ON v.id = a.version_id "
            "JOIN listing l ON l.id = v.listing_id "
            "JOIN review r ON r.version_id = v.id"
        ):
            assert decided_by == owner
            assert snapshot == content
            assert decided_at < expires_at

    @invariant()
    def every_version_past_the_check_passed_the_guard(self):
        unguarded = self.sql(
            "SELECT r.version_id FROM review r WHERE r.state NOT IN ('drafted', 'blocked') "
            "AND NOT EXISTS (SELECT 1 FROM guard_trace g "
            "                WHERE g.version_id = r.version_id AND g.passed = 1)"
        )
        assert unguarded == []

    @invariant()
    def expired_never_becomes_approved(self):
        self.expired |= {
            r[0] for r in self.sql("SELECT version_id FROM review WHERE state='expired'")
        }
        for version_id in self.expired:
            assert self.gate.state(version_id) == State.EXPIRED
            assert self.sql("SELECT 1 FROM approval WHERE version_id=:v", v=version_id) == []


def test_10_random_actions_never_commit_without_a_matching_approval():
    reached["committed"] = 0

    run_state_machine_as_test(
        GateMachine,
        settings=settings(
            max_examples=200,
            stateful_step_count=40,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow],
        ),
    )

    # Without this, the invariant could pass because nothing was ever published.
    assert reached["committed"] > 0
