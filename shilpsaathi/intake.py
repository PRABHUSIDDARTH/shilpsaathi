"""Turns an artisan's photos and voice note into a listing for the gate. No Telegram here.

hear() does the slow model and file work and may run in a worker thread. submit() talks to
the gate and must run where the gate's database connection lives.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from shilpsaathi.agents import Draft, Model, ModelError, build_story
from shilpsaathi.gate.content import ARTISAN_STATED, ListingContent
from shilpsaathi.gate.service import Buttons, Gate, State, Version
from shilpsaathi.guard import Evidence
from shilpsaathi.media import jpeg_copy
from shilpsaathi.pricing import Quote, cost_floor, load_comps, quote

log = logging.getLogger(__name__)
MAX_PHOTOS = 10
TELEGRAM_LIMIT = 4096
MODEL_PHOTO_SIDE = 1024  # ten such JPEGs stay far below Gemini's inline request limit
_MISSING = {"craft": "craft", "material": "material", "size_cm": "size in cm",
            "hours": "hours of work", "material_cost_inr": "material cost in rupees"}
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass
class _Last:
    """The latest listing made in this session, kept so that Edit can build on it."""

    listing_id: int
    transcript: str
    attributes: list[str]
    photos: list[tuple[str, Path]]


@dataclass
class _Session:
    photos: list[tuple[str, Path]] = field(default_factory=list)
    transcript: str = ""
    attributes: list[str] = field(default_factory=list)
    waiting: str | None = None  # "follow_up" or "edit"
    asked_at: datetime | None = None  # when the question reached the chat
    unseen: bool = False  # a photo joined after the attributes were observed
    last: _Last | None = None


@dataclass(frozen=True)
class Reply:
    kind: str  # need_photo, ask, send_again, error or ready
    text: str = ""
    content: ListingContent | None = None
    evidence: Evidence | None = None
    draft: Draft | None = None
    quote: Quote | None = None
    listing_id: int | None = None  # set when the reply edits an existing listing
    labour_rate_inr: float = 0
    overhead_inr: float = 0


@dataclass(frozen=True)
class Submitted:
    version: Version
    buttons: Buttons | None  # None when the guard blocked the version
    findings: tuple[str, ...] = ()


class Intake:
    def __init__(self, model: Model, comps_path: Path, labour_rate_inr: float, overhead_inr: float):
        self.model = model
        self._comps_path = Path(comps_path)
        self._labour = labour_rate_inr
        self._overhead = overhead_inr
        self._sessions: dict[int, _Session] = {}  # in memory: a restart forgets them

    def _session(self, user: int) -> _Session:
        return self._sessions.setdefault(user, _Session())

    def asked(self, user: int, at: datetime) -> None:
        """Note when the question now open reached the chat."""
        session = self._session(user)
        if session.waiting:
            session.asked_at = at

    def add_photo(self, user: int, sha: str, path: Path, sent_at: datetime | None = None) -> bool:
        """A photo starts (or adds to) a new listing and ends any open question.

        Except one sent before the question arrived: the artisan had not seen it yet, so the
        photo joins the item being asked about. True in that case.
        """
        session = self._session(user)
        late = bool(session.waiting and sent_at and session.asked_at
                    and sent_at <= session.asked_at)
        photos = session.photos
        if late and session.waiting == "edit":
            photos = session.last.photos
        elif session.waiting and not late:  # the open question was about the previous item
            session.photos, session.transcript, session.attributes = [], "", []
            session.waiting, session.unseen = None, False
            photos = session.photos
        if len(photos) < MAX_PHOTOS and sha not in (s for s, _ in photos):
            photos.append((sha, Path(path)))
            session.unseen = session.unseen or late
        return late

    def has_photos(self, user: int) -> bool:
        return bool(self._session(user).photos)

    def waiting_for(self, user: int) -> str | None:
        return self._session(user).waiting

    def end_edit(self, user: int, listing_id: int) -> None:
        """A decision on the listing ends any wait for a change to it."""
        session = self._session(user)
        if session.waiting == "edit" and session.last and session.last.listing_id == listing_id:
            session.waiting = None

    def start_edit(self, user: int, listing_id: int) -> bool:
        """Only for the session's own latest listing: the notes for older ones are gone.

        Refused while a follow-up question is open, so that its answer cannot become an edit.
        """
        session = self._session(user)
        if session.waiting == "follow_up":
            return False
        if session.last is None or session.last.listing_id != listing_id:
            return False
        session.waiting, session.asked_at = "edit", None
        return True

    def hear(
        self, user: int, maker_name: str, *, audio: bytes | None = None, mime: str = "",
        text: str | None = None,
    ) -> Reply:
        """A voice note or a text answer. Blocking: model calls and file reads."""
        session = self._session(user)
        if session.waiting is None and not session.photos:
            return Reply("need_photo", "Send photos of the item first, then a voice note.")
        try:
            model_photos = []
            if session.waiting is None:  # a new batch: check the photos before any model call
                model_photos, bad = _decode(session.photos)
                if bad:
                    return _unreadable(session, bad)
            if audio is not None:
                said = self.model.transcribe(audio, mime)
            else:
                said = (text or "").strip()
            if session.waiting == "edit":
                last = session.last
                transcript = f"{last.transcript}\n{said}"
                attributes, photos = last.attributes, last.photos
            elif session.waiting == "follow_up":
                transcript = f"{session.transcript}\n{said}"
                attributes, photos = session.attributes, session.photos
            else:
                transcript, photos = said, session.photos
                attributes = self.model.observe(model_photos)
            if session.waiting and session.unseen:  # look again, with the late photo
                model_photos, bad = _decode(photos)
                if bad:
                    log.warning("dropped %d undecodable photos", len(bad))
                    photos[:] = [p for n, p in enumerate(photos, start=1) if n not in bad]
                attributes = self.model.observe(model_photos)
                if session.waiting == "edit":
                    session.last.attributes = attributes
                else:
                    session.attributes = attributes
                session.unseen = False
            draft = self.model.draft(transcript, attributes)
        except (ModelError, OSError) as error:
            log.warning("intake failed: %s", error)
            return Reply("error", "I could not work on that just now. Please send it again.")

        unsaid = _unsaid_numbers(draft, transcript)
        missing = draft.missing() + unsaid
        if missing and session.waiting is None:
            session.transcript, session.attributes = transcript, attributes
            session.waiting, session.asked_at = "follow_up", None
            question = None if unsaid else draft.follow_up_question
            return Reply("ask", question or _question(missing))
        if missing:
            names = ", ".join(_MISSING[name] for name in missing)
            if session.waiting == "edit":
                return Reply("send_again", f"After that change I still need: {names}. "
                             "Nothing changed. Send the change again, with these details.")
            self._sessions[user] = _Session(last=session.last)
            return Reply("send_again", f"I still need: {names}. I never guess these. "
                         "Please send the photos and the voice note again, and say them.")

        priced = self._quote(draft)
        content = ListingContent(
            maker_name=maker_name,
            title=draft.title,
            story=build_story(draft.claims),
            price_low_inr=priced.low_inr,
            price_high_inr=priced.high_inr,
            claims=draft.listing_claims(),
            comps=priced.citations,
            photos=tuple(sha for sha, _ in photos),
            price_confidence=priced.confidence,
        )
        evidence = Evidence(transcript, tuple(attributes))
        listing_id = session.last.listing_id if session.waiting == "edit" else None
        session.transcript, session.attributes = transcript, attributes
        return Reply("ready", content=content, evidence=evidence, draft=draft, quote=priced,
                     listing_id=listing_id, labour_rate_inr=self._labour,
                     overhead_inr=self._overhead)

    def submit(self, gate: Gate, user: int, reply: Reply) -> Submitted:
        """Draft (or edit), check, and send for approval if the guard passes."""
        if reply.listing_id is None:
            version = gate.draft(user, reply.content, reply.evidence)
        else:
            version = gate.edit(reply.listing_id, user, reply.content, reply.evidence)
        session = self._session(user)
        photos = session.last.photos if reply.listing_id is not None else session.photos
        session.last = _Last(version.listing_id, reply.evidence.transcript,
                             list(reply.evidence.confirmed_attributes), photos)
        session.photos, session.transcript, session.attributes = [], "", []
        session.asked_at, session.unseen = None, False
        if gate.check(version.version_id) == State.BLOCKED:
            session.waiting = "edit"  # a corrected message makes the next version
            return Submitted(version, None, gate.findings(version.version_id))
        session.waiting = None
        return Submitted(version, gate.send_for_approval(version.version_id))

    def _quote(self, draft: Draft) -> Quote:
        try:
            loaded = load_comps(self._comps_path)
        except OSError:
            log.warning("comparables file missing: pricing from the cost floor only")
            comps = ()
        else:
            if loaded.refused:
                log.warning("%d comparable rows refused", len(loaded.refused))
            comps = loaded.comps
        floor = cost_floor(draft.material_cost_inr, draft.hours, self._labour, self._overhead)
        return quote(comps, draft.craft, draft.material, draft.size_cm, floor)


def _decode(photos: list[tuple[str, Path]]) -> tuple[list[tuple[bytes, str]], list[int]]:
    """Small JPEG copies without metadata for the model, and the positions that cannot be
    decoded. The stored originals are untouched.
    """
    copies, bad = [], []
    for position, (_, path) in enumerate(photos, start=1):
        copy = jpeg_copy(path.read_bytes(), MODEL_PHOTO_SIDE)
        if copy is None:
            bad.append(position)
        else:
            copies.append((copy, "image/jpeg"))
    return copies, bad


def _unreadable(session: _Session, bad: list[int]) -> Reply:
    """Drop the bad photos from the batch and keep the rest."""
    names = ", ".join(f"photo {position}" for position in bad)
    log.warning("dropped %d undecodable photos", len(bad))
    session.photos = [p for n, p in enumerate(session.photos, start=1) if n not in bad]
    return Reply("error", f"I could not open {names}, so I removed it from this item. Please "
                 "send it again as a normal photo (it may be damaged or too large), then "
                 "send the voice note again.")


def _unsaid_numbers(draft: Draft, transcript: str) -> list[str]:
    """Price inputs the model gave that the artisan never said. They count as missing.

    Numbers spoken as words ("six hours") are not recognised, so they are asked for again.
    """
    said = set()
    for number in _NUMBER.findall(transcript):
        try:
            said.add(float(number.replace(",", "")))
        except ValueError:
            pass
    return [
        name for name in ("size_cm", "hours", "material_cost_inr")
        if getattr(draft, name) is not None and float(getattr(draft, name)) not in said
    ]


def _question(missing: list[str]) -> str:
    return "Please tell me: " + ", ".join(_MISSING[name] for name in missing) + "."


def read_back(reply: Reply, minutes: float) -> list[str]:
    """Every published field, then the aids. Split to fit Telegram's message limit."""
    content, priced = reply.content, reply.quote
    lines = [
        "Draft listing. Nothing is public until you tap Approve.",
        "",
        f"Maker: {content.maker_name}",
        f"Title: {content.title}",
        f"Story: {content.story}",
    ]
    if content.price_confidence == "ok":
        lines.append(f"Price in rupees: {content.price_low_inr} to {content.price_high_inr} "
                     f"(confidence: ok, from {priced.matched} verified comparables)")
        if priced.below_cost:
            lines.append(f"Warning: these prices are below your cost floor of {priced.floor_inr}.")
    else:
        lines.append(f"Price in rupees: {content.price_low_inr} (confidence: "
                     f"{content.price_confidence}: cost floor only, "
                     "not enough verified comparables)")
    draft = reply.draft
    lines.append(
        f"Price inputs: craft {draft.craft}, material {draft.material}, size {draft.size_cm:g} cm, "
        f"{draft.hours:g} hours at {reply.labour_rate_inr:g} rupees an hour (assumed rate), "
        f"material {draft.material_cost_inr:g} rupees, overhead {reply.overhead_inr:g} rupees "
        f"(assumed): cost floor {priced.floor_inr} rupees"
    )
    if content.comps:
        lines.append("Comparable prices:")
        lines += [f"- {c.price_inr} rupees, {c.source_url}, seen {c.observed_at} "
                  f"(archived: {c.archived_url})" for c in content.comps]
    lines.append("Claims and where each comes from:")
    for n, claim in enumerate(content.claims, start=1):
        origin = "you said" if claim.source == ARTISAN_STATED else "seen in your photos"
        lines.append(f'{n}. {claim.text} ({origin}: "{claim.evidence}")')
    lines.append(f"Photos: {len(content.photos)}")
    lines += [
        "",
        "What I see in your photos (approving confirms these): "
        + (", ".join(reply.evidence.confirmed_attributes) or "nothing"),
        "",
        "Tamil summary (an aid for you only: not approved and not published):",
        reply.draft.tamil_summary or "-",
        "",
        f"This request expires in {minutes:g} minutes.",
    ]
    return split_message("\n".join(lines))


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split on line breaks where possible, so that no message is over the limit."""
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            parts.append(current)
            candidate = line
        current = candidate
    if current:
        parts.append(current)
    return parts
