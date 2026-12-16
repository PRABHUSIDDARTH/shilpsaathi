"""From Telegram intake to the public pages, over one database and media directory."""

import html
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from PIL.ExifTags import Base

from shilpsaathi.config import Config
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate
from shilpsaathi.web.app import create_app

from test_intake import COMPLETE, FakeModel, synthetic_jpeg
from test_telegram_bot import TOKEN
from test_telegram_intake import BASE_URL, FILES, Bot, keyboard

USER = 7305519846  # long and distinctive, so that finding it in a page means something


def test_an_approved_listing_is_served_without_exif_or_telegram_ids(tmp_path, monkeypatch):
    exif = Image.Exif()
    exif[Base.Make] = "Sentinel camera"
    photo = synthetic_jpeg(exif=exif)
    monkeypatch.setitem(FILES, "photo-large", photo)
    bot = Bot(tmp_path, FakeModel([COMPLETE]))
    bot.config = Config(TOKEN, frozenset({USER}), tmp_path / "media", db_path=bot.db,
                        public_base_url=BASE_URL)

    bot.say({"photo": [{"file_id": "photo-large", "file_unique_id": "p",
                        "width": 64, "height": 48}]}, user=USER)
    read_back = bot.say({"voice": {"file_id": "voice1", "file_unique_id": "v",
                                   "duration": 4}}, user=USER)
    bot.tap(keyboard(read_back.messages[-1])["Approve"], user=USER)
    # A second connection, opened the way the web process opens it.
    client = TestClient(create_app(
        Gate(open_database(bot.db), ttl_seconds=0),
        media_dir=bot.config.media_dir, public_base_url=BASE_URL,
    ))

    page = client.get("/p/1")
    served = client.get("/p/1/photo/1")
    audit = client.get("/p/1/audit")

    assert page.status_code == served.status_code == audit.status_code == 200
    text = html.unescape(page.text)
    assert "I weave palm leaf baskets." in text
    assert "₹480 (cost floor, low confidence: not enough verified comparables)" in text
    assert any(b"Sentinel camera" in path.read_bytes() for path in bot.config.media_dir.iterdir())
    assert served.headers["content-type"] == "image/jpeg"
    assert b"Sentinel camera" not in served.content
    with Image.open(BytesIO(served.content)) as copy:
        assert copy.format == "JPEG" and not copy.getexif() and "exif" not in copy.info
    assert str(USER) not in audit.text and "approved" in audit.text
