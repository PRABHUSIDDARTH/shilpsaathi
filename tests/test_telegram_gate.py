"""The /demo command and the Approve and Reject buttons, with only Telegram's HTTP faked."""

import asyncio
import json

import pytest
from telegram import Update

from shilpsaathi.channel.telegram_bot import build_application, run
from shilpsaathi.config import Config
from shilpsaathi.gate.service import State

from gate_helpers import ARTISAN, OTHER_ARTISAN, STRANGER, TTL_SECONDS, Clock, make_gate, raw_query
from test_telegram_bot import TOKEN, FakeTelegram, settle

BASE_URL = "https://shop.example.test"
DEMO = {"text": "/demo", "entities": [{"type": "bot_command", "offset": 0, "length": 5}]}


class Bot:
    def __init__(self, tmp_path):
        self.db = tmp_path / "bot.db"
        self.clock = Clock()
        self.gate = make_gate(self.db, self.clock)
        self.config = Config(
            TOKEN,
            frozenset({ARTISAN, OTHER_ARTISAN}),
            tmp_path / "media",
            db_path=self.db,
            public_base_url=BASE_URL,
        )

    def process(self, payload, fake=None, gate=True):
        fake = fake or FakeTelegram()

        async def go():
            app = build_application(self.config, request=fake, gate=self.gate if gate else None)
            async with app:
                await app.process_update(Update.de_json({"update_id": 1, **payload}, app.bot))
                await settle()

        asyncio.run(go())
        return fake

    def say(self, content, user=ARTISAN, chat_type="private", **kwargs):
        message = {
            "message_id": 1,
            "date": 1,
            "chat": {"id": user, "type": chat_type},
            "from": {"id": user, "is_bot": False, "first_name": "T"},
            **content,
        }
        return self.process({"message": message}, **kwargs)

    def tap(self, data, user=ARTISAN, chat_type="private", **kwargs):
        query = {
            "id": "query1",
            "chat_instance": "c",
            "data": data,
            "from": {"id": user, "is_bot": False, "first_name": "T"},
            "message": {"message_id": 2, "date": 1, "chat": {"id": ARTISAN, "type": chat_type}},
        }
        return self.process({"callback_query": query}, **kwargs)

    def demo(self):
        """Send /demo and return the two button tokens."""
        fake = self.say(DEMO)
        row = json_of(fake.messages[-1]["reply_markup"])["inline_keyboard"][0]
        assert [button["text"] for button in row] == ["Approve", "Reject"]
        return row[0]["callback_data"], row[1]["callback_data"]

    def rows(self, table):
        return raw_query(self.db, f"SELECT * FROM {table}")


def json_of(value):
    return json.loads(value) if isinstance(value, str) else value


@pytest.fixture
def bot(tmp_path):
    return Bot(tmp_path)


def test_demo_sends_everything_that_will_be_published_and_publishes_nothing(bot):
    fake = bot.say(DEMO)

    assert len(fake.sent) == 1
    content = json.loads(raw_query(bot.db, "SELECT content FROM listing_version")[0][0])
    # The demo leaves the later fields empty. Pinned, so that filling one breaks this test.
    assert (content.pop("claims"), content.pop("comps"), content.pop("photos")) == ([], [], [])
    assert content.pop("price_confidence") == "demo" and fake.sent[0].startswith("Demo listing")
    for value in content.values():
        assert str(value) in fake.sent[0]
    assert "demo" in fake.sent[0].lower()
    assert str(fake.messages[0]["chat_id"]) == str(ARTISAN)
    assert bot.gate.state(1) == State.PENDING
    assert bot.rows("published") == []


def test_the_buttons_carry_only_opaque_tokens(bot):
    approve, reject = bot.demo()

    for data in (approve, reject):
        assert len(data.encode()) <= 64
        assert raw_query(bot.db, "SELECT 1 FROM button WHERE token = ?", (data,))
        assert "basket" not in data.lower()


def test_approve_publishes_and_sends_the_link(bot):
    approve, _ = bot.demo()

    fake = bot.tap(approve)

    assert bot.gate.state(1) == State.COMMITTED
    assert len(bot.rows("published")) == 1
    assert len(fake.answers) == 1
    assert len(fake.sent) == 1 and f"{BASE_URL}/p/1" in fake.sent[0]


def test_a_second_tap_says_already_approved_and_adds_nothing(bot):
    approve, _ = bot.demo()
    bot.tap(approve)
    before = bot.rows("approval"), bot.rows("published")

    fake = bot.tap(approve)

    assert "already approved" in fake.answers[0]["text"].lower()
    assert f"{BASE_URL}/p/1" in fake.sent[0]
    assert (bot.rows("approval"), bot.rows("published")) == before


def test_tapping_again_finishes_a_publish_that_was_interrupted(bot):
    approve, _ = bot.demo()
    bot.gate.tap(approve, ARTISAN)  # approved, then the bot stopped before committing

    bot.tap(approve)

    assert bot.gate.state(1) == State.COMMITTED


def test_reject_publishes_nothing_and_approve_then_does_nothing(bot):
    approve, reject = bot.demo()

    fake = bot.tap(reject)
    assert "nothing was published" in fake.sent[0].lower()
    late = bot.tap(approve)

    assert "already" in late.answers[0]["text"].lower() and late.answers[0]["show_alert"]
    assert late.sent == []
    assert bot.gate.state(1) == State.REJECTED
    assert bot.rows("published") == []


def test_another_allowed_artisan_cannot_approve(bot):
    approve, _ = bot.demo()

    fake = bot.tap(approve, user=OTHER_ARTISAN)

    assert "only the artisan" in fake.answers[0]["text"].lower()
    assert fake.sent == []
    assert bot.rows("approval") == [] and bot.gate.state(1) == State.PENDING


@pytest.mark.parametrize(
    "user, chat_type", [(STRANGER, "private"), (ARTISAN, "group"), (ARTISAN, "supergroup")]
)
def test_taps_from_strangers_or_groups_never_reach_the_gate(bot, user, chat_type):
    approve, _ = bot.demo()
    audit_before = bot.rows("audit_event")

    fake = bot.tap(approve, user=user, chat_type=chat_type)

    assert len(fake.answers) == 1 and fake.sent == []
    assert bot.rows("audit_event") == audit_before and bot.rows("approval") == []


def test_an_artisan_removed_from_the_allowlist_cannot_approve(bot, tmp_path):
    approve, _ = bot.demo()
    bot.config = Config(TOKEN, frozenset({OTHER_ARTISAN}), tmp_path, db_path=bot.db)

    bot.tap(approve)

    assert bot.rows("approval") == []


def test_forged_button_data_is_refused(bot):
    bot.demo()

    fake = bot.tap("approve:1")

    assert fake.answers[0]["show_alert"] and fake.sent == []
    assert bot.rows("approval") == []


def test_a_late_tap_reports_expiry(bot):
    approve, _ = bot.demo()
    bot.clock.now += TTL_SECONDS

    fake = bot.tap(approve)

    assert "expired" in fake.answers[0]["text"].lower()
    assert bot.gate.state(1) == State.EXPIRED and bot.rows("published") == []


def test_a_button_for_an_edited_listing_is_refused(bot):
    from gate_helpers import changed

    approve, _ = bot.demo()
    bot.gate.edit(1, ARTISAN, changed(price_low_inr=1))

    fake = bot.tap(approve)

    assert "changed" in fake.answers[0]["text"].lower()
    assert bot.rows("approval") == []


def test_a_failed_publish_asks_the_artisan_to_tap_again(bot, monkeypatch):
    approve, _ = bot.demo()

    def broken(*args):
        raise RuntimeError("disk full")

    monkeypatch.setattr(bot.gate, "commit", broken)

    fake = bot.tap(approve)

    assert len(fake.sent) == 1 and "tap" in fake.sent[0].lower()
    assert "published" not in fake.sent[0].lower()
    assert str(fake.messages[0]["chat_id"]) == str(ARTISAN)


@pytest.mark.parametrize("user", [STRANGER])
def test_a_stranger_cannot_create_a_demo_listing(bot, user):
    fake = bot.say(DEMO, user=user)

    assert bot.rows("listing") == [] and "private" in fake.sent[0]


def test_demo_is_ignored_in_groups(bot):
    fake = bot.say(DEMO, chat_type="group")

    assert bot.rows("listing") == [] and fake.sent == []


def test_polling_asks_telegram_for_button_taps():
    seen = {}

    class App:
        def run_polling(self, **kwargs):
            seen.update(kwargs)

    run(App())

    assert set(seen["allowed_updates"]) == {Update.MESSAGE, Update.CALLBACK_QUERY}
