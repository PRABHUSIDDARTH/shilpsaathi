"""AI intake through the real python-telegram-bot stack. Telegram's HTTP and the Model are fakes."""

import asyncio
import hashlib
import json
import threading

import pytest
from telegram import Update

from shilpsaathi.channel.telegram_bot import build_application
from shilpsaathi.config import Config
from shilpsaathi.gate.service import State
from shilpsaathi.intake import Intake

from gate_helpers import ARTISAN, CONTENT, OTHER_ARTISAN, STRANGER, Clock, make_gate, raw_query
from test_intake import (
    ANSWER, BASE, COMPLETE, SHORT, TRANSCRIPT, FakeModel, comps_file, synthetic_jpeg,
)
from test_telegram_bot import TOKEN, FakeTelegram, settle

BASE_URL = "https://shop.example.test"
PHOTO = synthetic_jpeg()
VOICE = b"synthetic-ogg-bytes"
LATE_PHOTO = synthetic_jpeg(colour="green")
FILES = {"photo-large": PHOTO, "photo-late": LATE_PHOTO, "voice1": VOICE, "voice2": b"synthetic-edit-ogg"}


class Bot:
    def __init__(self, tmp_path, model, ai=True):
        self.db = tmp_path / "bot.db"
        self.gate = make_gate(self.db, Clock())
        self.model = model
        self.config = Config(TOKEN, frozenset({ARTISAN}), tmp_path / "media", db_path=self.db,
                             public_base_url=BASE_URL)
        self.intake = Intake(model, comps_file(tmp_path), 60, 0) if ai else None
        self.bot_sends_at = 0  # Telegram time of the bot's own messages

    def process(self, payload):
        fake = FakeTelegram(files=FILES)
        fake.sent_date = self.bot_sends_at

        async def go():
            app = build_application(self.config, request=fake, gate=self.gate, intake=self.intake)
            async with app:
                await app.process_update(Update.de_json({"update_id": 1, **payload}, app.bot))
                await settle()

        asyncio.run(go())
        return fake

    def say(self, content, user=ARTISAN, date=1):
        sender = {"id": user, "is_bot": False, "first_name": "Synthetic", "last_name": "Maker"}
        return self.process({"message": {"message_id": 1, "date": date, "from": sender,
                                         "chat": {"id": user, "type": "private"}, **content}})

    def tap(self, data, user=ARTISAN):
        return self.process({"callback_query": {
            "id": "q", "chat_instance": "c", "data": data,
            "from": {"id": user, "is_bot": False, "first_name": "Synthetic"},
            "message": {"message_id": 2, "date": 1, "chat": {"id": user, "type": "private"}},
        }})

    def photo(self, file_id="photo-large", date=1):
        return self.say({"photo": [{"file_id": file_id, "file_unique_id": file_id,
                                    "width": 1280, "height": 960}]}, date=date)

    def voice(self, file_id="voice1"):
        return self.say({"voice": {"file_id": file_id, "file_unique_id": file_id, "duration": 4}})


def keyboard(message):
    markup = message.get("reply_markup")
    markup = json.loads(markup) if isinstance(markup, str) else markup
    return {b["text"]: b["callback_data"] for b in markup["inline_keyboard"][0]} if markup else None


def test_end_to_end_photo_and_voice_note_to_a_published_listing(tmp_path):
    bot = Bot(tmp_path, FakeModel([COMPLETE]))

    stored = bot.photo()
    assert len(stored.sent) == 1 and hashlib.sha256(PHOTO).hexdigest() in stored.sent[0]

    read_back = bot.voice()

    assert ("transcribe", VOICE, "audio/ogg") in bot.model.calls
    buttons = keyboard(read_back.messages[-1])
    assert list(buttons) == ["Approve", "Edit", "Reject"]
    assert all(keyboard(m) is None for m in read_back.messages[:-1])
    text = "\n".join(read_back.sent)
    assert "Maker: Synthetic Maker" in text
    assert "Story: I weave palm leaf baskets. It is round." in text
    assert "not approved" in text and "cost floor only" in text
    assert bot.gate.state(1) == State.PENDING
    assert raw_query(bot.db, "SELECT passed FROM guard_trace") == [(1,)]
    assert raw_query(bot.db, "SELECT transcript FROM evidence") == [(TRANSCRIPT,)]
    assert raw_query(bot.db, "SELECT * FROM published") == []

    approved = bot.tap(buttons["Approve"])

    assert bot.gate.state(1) == State.COMMITTED
    assert f"{BASE_URL}/p/1" in approved.sent[-1]
    published = bot.gate.published_content(1)
    assert published.maker_name == "Synthetic Maker"
    assert published.photos == (hashlib.sha256(PHOTO).hexdigest(),)
    assert published.price_confidence == "low" and published.price_low_inr == 480
    assert [e.action for e in bot.gate.audit(1)] == [
        "drafted", "checked", "pending", "approved", "committed"]


def test_one_follow_up_answered_by_text(tmp_path):
    bot = Bot(tmp_path, FakeModel([BASE, COMPLETE], transcripts=(SHORT,)))
    bot.photo()

    asked = bot.voice()
    assert asked.sent[-1] == BASE["follow_up_question"] and keyboard(asked.messages[-1]) is None

    answered = bot.say({"text": ANSWER})

    assert list(keyboard(answered.messages[-1])) == ["Approve", "Edit", "Reject"]
    assert raw_query(bot.db, "SELECT transcript FROM evidence") == [(f"{SHORT}\n{ANSWER}",)]


def test_edit_makes_a_new_version_that_must_be_approved_again(tmp_path):
    renamed = {**COMPLETE, "title": "Round palm leaf basket"}
    bot = Bot(tmp_path, FakeModel([COMPLETE, renamed]))
    bot.photo()
    first = keyboard(bot.voice().messages[-1])

    asked = bot.tap(first["Edit"])
    assert "voice" in asked.sent[-1] and "text" in asked.sent[-1]

    second = keyboard(bot.say({"text": "Call it round."}).messages[-1])

    assert bot.gate.state(1) == State.EDITED and bot.gate.state(2) == State.PENDING
    refused = bot.tap(first["Approve"])
    assert refused.answers[-1]["show_alert"] and bot.gate.state(1) == State.EDITED
    bot.tap(second["Approve"])
    assert bot.gate.published_content(1).title == "Round palm leaf basket"


def test_edit_is_refused_while_another_item_waits_for_an_answer(tmp_path):
    bot = Bot(tmp_path, FakeModel([COMPLETE, BASE, COMPLETE], transcripts=(TRANSCRIPT, SHORT)))
    bot.photo()
    first = keyboard(bot.voice().messages[-1])
    bot.photo()
    assert bot.voice().sent[-1] == BASE["follow_up_question"]

    refused = bot.tap(first["Edit"])

    assert "answer" in refused.sent[-1].lower() and "nothing changed" in refused.sent[-1].lower()
    assert bot.intake.waiting_for(ARTISAN) == "follow_up"
    answered = bot.say({"text": ANSWER})
    assert list(keyboard(answered.messages[-1])) == ["Approve", "Edit", "Reject"]
    assert raw_query(bot.db, "SELECT listing_id, version FROM listing_version") == [(1, 1), (2, 1)]
    assert bot.gate.state(1) == State.PENDING


def test_edit_from_someone_else_is_refused(tmp_path):
    bot = Bot(tmp_path, FakeModel([COMPLETE]))
    bot.config = Config(TOKEN, frozenset({ARTISAN, STRANGER}), tmp_path / "media",
                        db_path=bot.db, public_base_url=BASE_URL)
    bot.photo()
    edit = keyboard(bot.voice().messages[-1])["Edit"]

    fake = bot.tap(edit, user=STRANGER)

    assert fake.answers[-1]["show_alert"] and bot.intake.waiting_for(STRANGER) is None
    assert bot.intake.waiting_for(ARTISAN) is None


def test_a_blocked_listing_lists_the_findings_and_sends_no_buttons(tmp_path):
    planted = {**COMPLETE, "title": "Royal palm leaf basket"}
    bot = Bot(tmp_path, FakeModel([planted]))
    bot.photo()

    fake = bot.voice()

    assert all(keyboard(m) is None for m in fake.messages)
    assert "blocked term: royal" in fake.sent[-1] and "Nothing was sent" in fake.sent[-1]
    assert bot.gate.state(1) == State.BLOCKED
    assert raw_query(bot.db, "SELECT * FROM button") == []


def test_a_long_read_back_is_split_with_the_buttons_on_the_last_message(tmp_path):
    long_claims = [{"text": f"I wove section {n} by hand.", "source": "ARTISAN_STATED",
                    "evidence": f"section {n} by hand"} for n in range(120)]
    transcript = " ".join(f"I wove section {n} by hand." for n in range(120)) + f" {TRANSCRIPT}"
    bot = Bot(tmp_path, FakeModel([{**COMPLETE, "claims": long_claims}], transcripts=(transcript,)))
    bot.photo()

    fake = bot.voice()

    assert len(fake.messages) >= 3 and all(len(t) <= 4096 for t in fake.sent)
    assert keyboard(fake.messages[-1]) and all(keyboard(m) is None for m in fake.messages[:-1])


def test_without_a_gemini_key_the_bot_says_ai_intake_is_off(tmp_path):
    bot = Bot(tmp_path, FakeModel([]), ai=False)
    start = {"text": "/start", "entities": [{"type": "bot_command", "offset": 0, "length": 6}]}

    assert "AI intake is off" in bot.say(start).sent[0]
    assert len(bot.voice().sent) == 1 and bot.model.calls == []
    assert bot.say({"text": "hello"}).sent == ["You said: hello"]


def test_text_with_no_open_question_is_still_echoed(tmp_path):
    bot = Bot(tmp_path, FakeModel([]))

    assert bot.say({"text": "hello"}).sent == ["You said: hello"]


def test_a_decision_after_edit_ends_the_wait_for_a_change(tmp_path):
    bot = Bot(tmp_path, FakeModel([COMPLETE]))
    bot.photo()
    buttons = keyboard(bot.voice().messages[-1])
    bot.tap(buttons["Edit"])

    bot.tap(buttons["Approve"])

    assert bot.intake.waiting_for(ARTISAN) is None
    assert bot.say({"text": "thanks"}).sent == ["You said: thanks"]
    assert bot.gate.state(1) == State.COMMITTED


class SlowModel(FakeModel):
    """Transcription waits until the test lets it go, like a slow Gemini call."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.release = threading.Event()

    def transcribe(self, audio, mime):
        assert self.release.wait(10), "the test never released the model"
        return super().transcribe(audio, mime)


def test_a_slow_intake_blocks_no_one_else_and_one_artisans_updates_stay_in_order(tmp_path):
    bot = Bot(tmp_path, SlowModel([COMPLETE]))
    bot.config = Config(TOKEN, frozenset({ARTISAN, OTHER_ARTISAN}), tmp_path / "media",
                        db_path=bot.db, public_base_url=BASE_URL)
    other = bot.gate.draft(OTHER_ARTISAN, CONTENT)
    bot.gate.check(other.version_id)
    other_buttons = bot.gate.send_for_approval(other.version_id)
    fake = FakeTelegram(files=FILES)

    def message(n, content, user=ARTISAN):
        sender = {"id": user, "is_bot": False, "first_name": "Synthetic", "last_name": "Maker"}
        return {"update_id": n, "message": {"message_id": n, "date": 1, "from": sender,
                                            "chat": {"id": user, "type": "private"}, **content}}

    updates = [
        message(1, {"photo": [{"file_id": "photo-large", "file_unique_id": "p",
                               "width": 1280, "height": 960}]}),
        message(2, {"voice": {"file_id": "voice1", "file_unique_id": "v", "duration": 4}}),
        message(3, {"text": "hello"}),
    ]
    tap = {"update_id": 4, "callback_query": {
        "id": "q", "chat_instance": "c", "data": other_buttons.approve,
        "from": {"id": OTHER_ARTISAN, "is_bot": False, "first_name": "Other"},
        "message": {"message_id": 9, "date": 1,
                    "chat": {"id": OTHER_ARTISAN, "type": "private"}},
    }}

    async def go():
        app = build_application(bot.config, request=fake, gate=bot.gate, intake=bot.intake)
        async with app:
            for update in updates:
                await app.process_update(Update.de_json(update, app.bot))
            await app.process_update(Update.de_json(tap, app.bot))
            for _ in range(500):  # the other artisan is answered while the model is stuck
                if fake.answers:
                    break
                await asyncio.sleep(0.01)
            assert fake.answers and fake.answers[0]["text"] == "Approved"
            assert bot.gate.state(other.version_id) == State.COMMITTED
            assert not any(text.startswith("You said") for text in fake.sent)
            bot.model.release.set()
            await settle()

    asyncio.run(go())

    assert bot.gate.state(other.version_id + 1) == State.PENDING  # the photo came first
    read_back = next(n for n, text in enumerate(fake.sent) if text.startswith("Draft listing"))
    assert fake.sent.index("You said: hello") > read_back


def test_a_truncated_photo_is_reported_and_a_resent_one_works(tmp_path, monkeypatch):
    monkeypatch.setitem(FILES, "photo-large", PHOTO[: len(PHOTO) // 2])
    bot = Bot(tmp_path, FakeModel([COMPLETE]))
    bot.photo()

    assert "send it again" in bot.voice().sent[-1].lower()

    monkeypatch.setitem(FILES, "photo-large", PHOTO)
    bot.photo()
    assert keyboard(bot.voice().messages[-1])
    assert bot.gate.state(1) == State.PENDING


@pytest.mark.parametrize("sent_at", [990, 1000])
def test_a_photo_sent_before_the_question_arrived_joins_the_item(tmp_path, sent_at):
    bot = Bot(tmp_path, FakeModel([BASE, COMPLETE], transcripts=(SHORT,)))
    bot.photo(date=900)
    bot.bot_sends_at = 1000
    assert bot.voice().sent[-1] == BASE["follow_up_question"]

    late = bot.photo("photo-late", date=sent_at)  # sent while the bot was still working

    assert "answer my question" in late.sent[-1].lower()
    assert bot.intake.waiting_for(ARTISAN) == "follow_up"

    answered = bot.say({"text": ANSWER}, date=1100)

    assert list(keyboard(answered.messages[-1])) == ["Approve", "Edit", "Reject"]
    assert [len(c[1]) for c in bot.model.calls if c[0] == "observe"] == [1, 2]
    assert "Photos: 2" in "\n".join(answered.sent)


def test_a_photo_sent_after_the_question_still_starts_a_new_item(tmp_path):
    bot = Bot(tmp_path, FakeModel([BASE], transcripts=(SHORT,)))
    bot.photo(date=900)
    bot.bot_sends_at = 1000
    bot.voice()

    later = bot.photo("photo-late", date=1001)

    assert "answer my question" not in later.sent[-1].lower()
    assert bot.intake.waiting_for(ARTISAN) is None


def test_a_late_photo_is_kept_when_the_guard_asked_for_a_correction(tmp_path):
    blocked = {**COMPLETE, "title": "Organic palm leaf basket"}
    bot = Bot(tmp_path, FakeModel([blocked, COMPLETE]))
    bot.photo(date=900)
    bot.bot_sends_at = 1000
    assert "blocked" in bot.voice().sent[-1]

    bot.photo("photo-late", date=995)
    fixed = bot.say({"text": "Call it a palm leaf basket."}, date=1100)

    assert "Photos: 2" in "\n".join(fixed.sent)
