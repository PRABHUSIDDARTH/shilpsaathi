"""The approval state machine. Every change goes through here.

Drafted -> Checked -> Pending -> Approved -> Committed, with Blocked, Edited, Rejected and
Expired as the other ways out. The database enforces the same rules again (schema.sql).
"""

import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import Connection, Engine, text

from shilpsaathi.gate.content import ListingContent, content_hash
from shilpsaathi.guard import Evidence, Report, check_listing


class State(StrEnum):
    DRAFTED = "drafted"
    CHECKED = "checked"
    BLOCKED = "blocked"
    PENDING = "pending"
    EDITED = "edited"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    COMMITTED = "committed"


class Outcome(StrEnum):
    APPROVED = "approved"
    ALREADY_APPROVED = "already_approved"
    REJECTED = "rejected"
    REFUSED = "refused"
    EDIT_REQUESTED = "edit_requested"


class Refusal(StrEnum):
    UNKNOWN_BUTTON = "unknown_button"
    NOT_OWNER = "not_owner"
    SUPERSEDED = "superseded"
    ALREADY_DECIDED = "already_decided"
    NOT_PENDING = "not_pending"
    EXPIRED = "expired"


class GateError(Exception):
    """The requested step is not allowed. Nothing was changed."""


@dataclass(frozen=True)
class Version:
    listing_id: int
    version_id: int
    version: int
    content_hash: str


@dataclass(frozen=True)
class Buttons:
    approve: str
    reject: str
    edit: str


@dataclass(frozen=True)
class TapResult:
    outcome: Outcome
    refusal: Refusal | None = None
    listing_id: int | None = None
    version_id: int | None = None
    approval_id: int | None = None
    previous_title: str | None = None


@dataclass(frozen=True)
class AuditEntry:
    actor: str
    action: str
    version: int
    at: float


@dataclass(frozen=True)
class AuditVersion:
    version: int
    state: State
    approved_at: float | None
    content_hash: str | None


NO_EVIDENCE = "no evidence was recorded for this version"


def default_guard(content: ListingContent, evidence: Evidence | None) -> Report:
    """The Faithfulness Guard. Only the made-up demo listing, with no claims, needs no evidence."""
    if evidence is None:
        return Report(True, ()) if not _needs_evidence(content) else Report(False, (NO_EVIDENCE,))
    return check_listing(content, evidence)


def _needs_evidence(content: ListingContent) -> bool:
    return content.price_confidence != "demo" or bool(content.claims)


_VERSION = text(
    "SELECT v.id, v.listing_id, v.version, v.content, v.content_hash, l.artisan_id, "
    "r.state, r.expires_at, "
    "EXISTS (SELECT 1 FROM listing_version n WHERE n.listing_id = v.listing_id "
    "        AND n.version > v.version) AS superseded "
    "FROM listing_version v JOIN listing l ON l.id = v.listing_id "
    "JOIN review r ON r.version_id = v.id WHERE v.id = :id"
)


class Gate:
    def __init__(
        self,
        engine: Engine,
        ttl_seconds: float,
        clock: Callable[[], float] = time.time,
        guard: Callable[[ListingContent, Evidence | None], Report] = default_guard,
    ):
        self.engine = engine
        self._ttl = ttl_seconds
        self._clock = clock
        self._guard = guard

    # Preparing a listing

    def draft(
        self, artisan_id: int, content: ListingContent, evidence: Evidence | None = None
    ) -> Version:
        with self.engine.begin() as db:
            listing_id = db.execute(
                text("INSERT INTO listing (artisan_id) VALUES (:a)"), {"a": artisan_id}
            ).lastrowid
            return self._add_version(db, listing_id, 1, content, artisan_id, evidence)

    def edit(
        self,
        listing_id: int,
        user_id: int,
        content: ListingContent,
        evidence: Evidence | None = None,
    ) -> Version:
        """Any change makes a new version, which needs its own check and approval."""
        with self.engine.begin() as db:
            latest = db.execute(
                text(
                    "SELECT id FROM listing_version WHERE listing_id = :l "
                    "ORDER BY version DESC LIMIT 1"
                ),
                {"l": listing_id},
            ).scalar()
            if latest is None:
                raise GateError("no such listing")
            old = self._version(db, latest)
            if old.artisan_id != user_id:
                raise GateError("only the artisan who owns the listing can edit it")
            if old.state == State.PENDING:
                self._set_state(db, old.id, State.EDITED, user_id)
            return self._add_version(
                db, listing_id, old.version + 1, content, user_id, evidence
            )

    def check(self, version_id: int) -> State:
        with self.engine.begin() as db:
            version = self._require(db, version_id, State.DRAFTED)
            content = ListingContent.from_canonical(version.content)
            evidence = self._evidence(db, version_id)
            if evidence is None and _needs_evidence(content):
                report = Report(False, (NO_EVIDENCE,))  # whatever guard is installed
            else:
                report = self._guard(content, evidence)
            state = State.CHECKED if report.passed else State.BLOCKED
            db.execute(
                text(
                    "INSERT INTO guard_trace (version_id, passed, findings, at) "
                    "VALUES (:v, :p, :f, :at)"
                ),
                {
                    "v": version_id,
                    "p": int(report.passed),
                    "f": json.dumps(list(report.findings), ensure_ascii=False),
                    "at": self._clock(),
                },
            )
            self._set_state(db, version_id, state, "gate")
            return state

    def send_for_approval(self, version_id: int) -> Buttons:
        with self.engine.begin() as db:
            self._require(db, version_id, State.CHECKED)
            db.execute(
                text(
                    "UPDATE review SET state = 'pending', expires_at = :e "
                    "WHERE version_id = :v"
                ),
                {"e": self._clock() + self._ttl, "v": version_id},
            )
            self._audit(db, "gate", State.PENDING, version_id)
            buttons = Buttons(*(secrets.token_urlsafe(16) for _ in range(3)))
            for token, decision in ((buttons.approve, "approved"), (buttons.reject, "rejected")):
                db.execute(
                    text(
                        "INSERT INTO button (token, version_id, decision) VALUES (:t, :v, :d)"
                    ),
                    {"t": token, "v": version_id, "d": decision},
                )
            db.execute(
                text("INSERT INTO edit_button (token, version_id) VALUES (:t, :v)"),
                {"t": buttons.edit, "v": version_id},
            )
            return buttons

    # The artisan's decision

    def tap(self, token: str, user_id: int) -> TapResult:
        """Handle button data from Telegram. `user_id` must come from Telegram itself."""
        with self.engine.begin() as db:
            button = db.execute(
                text("SELECT version_id, decision FROM button WHERE token = :t"), {"t": token}
            ).first()
            if button is None:
                edit = db.execute(
                    text("SELECT version_id FROM edit_button WHERE token = :t"), {"t": token}
                ).scalar()
                if edit is None:
                    return self._refuse(db, user_id, Refusal.UNKNOWN_BUTTON, None)
                return self._edit_request(db, self._version(db, edit), user_id)

            version = self._version(db, button.version_id)
            if version.artisan_id != user_id:
                return self._refuse(db, user_id, Refusal.NOT_OWNER, version)
            if version.superseded:
                return self._refuse(db, user_id, Refusal.SUPERSEDED, version)

            record = db.execute(
                text(
                    "SELECT id, decision, button_token FROM approval WHERE version_id = :v"
                ),
                {"v": version.id},
            ).first()
            if record is not None:
                if record.decision == "approved" and record.button_token == token:
                    return TapResult(
                        Outcome.ALREADY_APPROVED,
                        listing_id=version.listing_id,
                        version_id=version.id,
                        approval_id=record.id,
                    )
                return self._refuse(db, user_id, Refusal.ALREADY_DECIDED, version)

            if version.state == State.EXPIRED:
                return self._refuse(db, user_id, Refusal.EXPIRED, version)
            if version.state != State.PENDING:
                return self._refuse(db, user_id, Refusal.NOT_PENDING, version)

            now = self._clock()
            if now >= version.expires_at:
                self._set_state(db, version.id, State.EXPIRED, "gate")
                return TapResult(
                    Outcome.REFUSED,
                    Refusal.EXPIRED,
                    listing_id=version.listing_id,
                    version_id=version.id,
                )

            approval_id = db.execute(
                text(
                    "INSERT INTO approval (version_id, content_snapshot, content_hash, "
                    "decision, decided_by, button_token, decided_at) "
                    "VALUES (:v, :s, :h, :d, :u, :t, :at)"
                ),
                {
                    "v": version.id,
                    "s": version.content,
                    "h": version.content_hash,
                    "d": button.decision,
                    "u": user_id,
                    "t": token,
                    "at": now,
                },
            ).lastrowid
            self._set_state(db, version.id, State(button.decision), user_id)
            return TapResult(
                Outcome(button.decision),
                listing_id=version.listing_id,
                version_id=version.id,
                approval_id=approval_id,
            )

    def _edit_request(self, db: Connection, version, user_id: int) -> TapResult:
        """Edit changes nothing yet: the change arrives later and goes through edit()."""
        if version.artisan_id != user_id:
            return self._refuse(db, user_id, Refusal.NOT_OWNER, version)
        if version.superseded:
            return self._refuse(db, user_id, Refusal.SUPERSEDED, version)
        decided = db.execute(
            text("SELECT 1 FROM approval WHERE version_id = :v"), {"v": version.id}
        ).first()
        if decided is not None:
            return self._refuse(db, user_id, Refusal.ALREADY_DECIDED, version)
        if version.state == State.EXPIRED:
            return self._refuse(db, user_id, Refusal.EXPIRED, version)
        if version.state != State.PENDING:
            return self._refuse(db, user_id, Refusal.NOT_PENDING, version)
        if self._clock() >= version.expires_at:
            self._set_state(db, version.id, State.EXPIRED, "gate")
            return TapResult(
                Outcome.REFUSED, Refusal.EXPIRED, version.listing_id, version.id
            )
        self._audit(db, user_id, Outcome.EDIT_REQUESTED, version.id)
        return TapResult(
            Outcome.EDIT_REQUESTED, listing_id=version.listing_id, version_id=version.id,
            previous_title=ListingContent.from_canonical(version.content).title,
        )

    # Publishing

    def commit(self, version_id: int, approval_id: int | None) -> int:
        """Publish an approved version. Returns the listing ID. Safe to repeat."""
        with self.engine.begin() as db:
            version = self._version(db, version_id)
            done = db.execute(
                text("SELECT approval_id FROM published WHERE version_id = :v"),
                {"v": version_id},
            ).scalar()
            if done is not None and done == approval_id:
                return version.listing_id

            record = db.execute(
                text(
                    "SELECT version_id, content_hash, decision FROM approval WHERE id = :a"
                ),
                {"a": approval_id},
            ).first()
            if record is None or record.decision != "approved":
                raise GateError("no Approved record")
            if record.content_hash != content_hash(version.content):
                raise GateError("content hash mismatch: this is not what was approved")
            if record.version_id != version_id:
                raise GateError("the approval belongs to another version")
            if version.superseded:
                raise GateError("a newer version exists and needs its own approval")
            if version.state != State.APPROVED:
                raise GateError(f"cannot publish a version that is {version.state}")

            # The trigger on this table re-checks the approval and marks the version committed.
            db.execute(
                text(
                    "INSERT INTO published (version_id, listing_id, approval_id, "
                    "content_hash, published_at) VALUES (:v, :l, :a, :h, :at)"
                ),
                {
                    "v": version_id,
                    "l": version.listing_id,
                    "a": approval_id,
                    "h": record.content_hash,
                    "at": self._clock(),
                },
            )
            self._audit(db, "gate", State.COMMITTED, version_id)
            return version.listing_id

    # Reading

    def state(self, version_id: int) -> State:
        with self.engine.begin() as db:
            return State(self._version(db, version_id).state)

    def findings(self, version_id: int) -> tuple[str, ...] | None:
        """What the guard found, or None if the version has not been checked."""
        with self.engine.begin() as db:
            stored = db.execute(
                text("SELECT findings FROM guard_trace WHERE version_id = :v"), {"v": version_id}
            ).scalar()
        return None if stored is None else tuple(json.loads(stored))

    def audit(self, listing_id: int) -> list[AuditEntry]:
        """Every recorded event for the listing's versions, oldest first.

        Actors are Telegram user IDs or "gate"; a public view must not show the IDs.
        """
        with self.engine.begin() as db:
            rows = db.execute(
                text(
                    "SELECT e.actor, e.action, v.version, e.at FROM audit_event e "
                    "JOIN listing_version v ON v.id = e.version_id "
                    "WHERE v.listing_id = :l ORDER BY e.id"
                ),
                {"l": listing_id},
            ).all()
        return [AuditEntry(*row) for row in rows]

    def published_content(self, listing_id: int) -> ListingContent | None:
        """The newest published version, read from the snapshot the artisan approved."""
        with self.engine.begin() as db:
            snapshot = db.execute(
                text(
                    "SELECT a.content_snapshot FROM published p "
                    "JOIN approval a ON a.id = p.approval_id "
                    "JOIN listing_version v ON v.id = p.version_id "
                    "WHERE p.listing_id = :l ORDER BY v.version DESC LIMIT 1"
                ),
                {"l": listing_id},
            ).scalar()
        return None if snapshot is None else ListingContent.from_canonical(snapshot)

    def audit_versions(self, listing_id: int) -> list[AuditVersion]:
        """Version states, with approval details for published versions only."""
        with self.engine.begin() as db:
            rows = db.execute(
                text(
                    "SELECT v.version, r.state, a.decided_at, p.content_hash "
                    "FROM listing_version v JOIN review r ON r.version_id = v.id "
                    "LEFT JOIN published p ON p.version_id = v.id "
                    "LEFT JOIN approval a ON a.id = p.approval_id "
                    "WHERE v.listing_id = :l ORDER BY v.version"
                ),
                {"l": listing_id},
            ).all()
        return [AuditVersion(version, State(state), at, digest) for version, state, at, digest in rows]

    # Internal

    def _add_version(
        self,
        db: Connection,
        listing_id: int,
        number: int,
        content: ListingContent,
        actor,
        evidence: Evidence | None,
    ) -> Version:
        canonical = content.canonical()
        digest = content_hash(canonical)
        version_id = db.execute(
            text(
                "INSERT INTO listing_version (listing_id, version, content, content_hash) "
                "VALUES (:l, :n, :c, :h)"
            ),
            {"l": listing_id, "n": number, "c": canonical, "h": digest},
        ).lastrowid
        db.execute(
            text("INSERT INTO review (version_id, state) VALUES (:v, 'drafted')"),
            {"v": version_id},
        )
        if evidence is not None:
            db.execute(
                text(
                    "INSERT INTO evidence (version_id, transcript, attributes) "
                    "VALUES (:v, :t, :a)"
                ),
                {
                    "v": version_id,
                    "t": evidence.transcript,
                    "a": json.dumps(list(evidence.confirmed_attributes), ensure_ascii=False),
                },
            )
        self._audit(db, actor, State.DRAFTED, version_id)
        return Version(listing_id, version_id, number, digest)

    def _evidence(self, db: Connection, version_id: int) -> Evidence | None:
        row = db.execute(
            text("SELECT transcript, attributes FROM evidence WHERE version_id = :v"),
            {"v": version_id},
        ).first()
        return None if row is None else Evidence(row.transcript, tuple(json.loads(row.attributes)))

    def _version(self, db: Connection, version_id: int):
        row = db.execute(_VERSION, {"id": version_id}).first()
        if row is None:
            raise GateError("no such version")
        return row

    def _require(self, db: Connection, version_id: int, state: State):
        version = self._version(db, version_id)
        if version.superseded:
            raise GateError("a newer version exists")
        if version.state != state:
            raise GateError(f"the version is {version.state}, not {state}")
        return version

    def _set_state(self, db: Connection, version_id: int, state: State, actor) -> None:
        db.execute(
            text("UPDATE review SET state = :s WHERE version_id = :v"),
            {"s": state.value, "v": version_id},
        )
        self._audit(db, actor, state, version_id)

    def _refuse(self, db: Connection, user_id: int, reason: Refusal, version) -> TapResult:
        self._audit(db, user_id, f"refused:{reason}", version.id if version else None)
        return TapResult(
            Outcome.REFUSED,
            reason,
            listing_id=version.listing_id if version else None,
            version_id=version.id if version else None,
        )

    def _audit(self, db: Connection, actor, action: str, version_id: int | None) -> None:
        db.execute(
            text(
                "INSERT INTO audit_event (actor, action, version_id, at) "
                "VALUES (:who, :what, :v, :at)"
            ),
            {"who": str(actor), "what": str(action), "v": version_id, "at": self._clock()},
        )
