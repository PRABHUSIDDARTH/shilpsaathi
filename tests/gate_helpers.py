"""Shared setup for the gate tests. The raw_* helpers bypass the gate on purpose."""

import sqlite3
from dataclasses import replace

from shilpsaathi.gate.content import ListingContent
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate

ARTISAN = 111
OTHER_ARTISAN = 222  # also an allowed artisan, but not the owner of the listing
STRANGER = 999
TTL_SECONDS = 3600

CONTENT = ListingContent(
    maker_name="Test Maker",
    title="Palm-leaf basket",
    story="I weave these at home.",
    price_low_inr=400,
    price_high_inr=550,
)


def changed(**fields) -> ListingContent:
    return replace(CONTENT, **fields)


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_gate(path=None, clock=None, **kwargs) -> Gate:
    return Gate(open_database(path), ttl_seconds=TTL_SECONDS, clock=clock or Clock(), **kwargs)


def pending(gate: Gate, content=CONTENT, artisan=ARTISAN):
    """A listing waiting for the artisan: returns (version, buttons)."""
    version = gate.draft(artisan, content)
    gate.check(version.version_id)
    return version, gate.send_for_approval(version.version_id)


def resend(gate: Gate, listing_id: int, content, artisan=ARTISAN):
    """Edit a listing and take the new version back to the artisan."""
    version = gate.edit(listing_id, artisan, content)
    gate.check(version.version_id)
    return version, gate.send_for_approval(version.version_id)


def raw_query(path, sql, args=()):
    connection = sqlite3.connect(path)
    try:
        with connection:
            return connection.execute(sql, args).fetchall()
    finally:
        connection.close()


def raw_publish(path, listing_id, version_id, approval_id, content_hash, verb="INSERT"):
    raw_query(
        path,
        f"{verb} INTO published (listing_id, version_id, approval_id, content_hash, "
        "published_at) VALUES (?, ?, ?, ?, 0)",
        (listing_id, version_id, approval_id, content_hash),
    )
