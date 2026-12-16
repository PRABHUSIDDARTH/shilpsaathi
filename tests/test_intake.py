"""Intake without Telegram: a fake Model, real pricing, real guard and a real gate."""

import csv
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image
from PIL.ExifTags import Base, GPS

from shilpsaathi.agents import Draft, ModelError
from shilpsaathi.gate.service import State
from shilpsaathi.intake import Intake, read_back, split_message

from gate_helpers import ARTISAN, make_gate

# Everything below is synthetic test data, not a real artisan, clip or comparable.
SHA = "a" * 64
SHORT = "I weave palm leaf baskets. This one is 30 cm wide."
ANSWER = "It took 6 hours and the leaf cost 120 rupees."
TRANSCRIPT = f"{SHORT} {ANSWER}"
BASE = {
    "title": "Palm leaf basket",
    "claims": [
        {"text": "I weave palm leaf baskets.", "source": "ARTISAN_STATED",
         "evidence": "I weave palm leaf baskets"},
        {"text": "It is round.", "source": "IMAGE_OBSERVED", "evidence": "round"},
    ],
    "craft": "basket", "material": "palm leaf", "size_cm": 30,
    "hours": None, "material_cost_inr": None,
    "follow_up_question": "How many hours did it take, and what did the leaf cost?",
    "tamil_summary": "பனை ஓலை கூடை",
}
COMPLETE = {**BASE, "hours": 6, "material_cost_inr": 120, "follow_up_question": None}


class FakeModel:
    def __init__(self, drafts, transcripts=(TRANSCRIPT,), attributes=("round", "brown")):
        self.drafts = [Draft.model_validate(d) for d in drafts]
        self.transcripts = list(transcripts)
        self.attributes = list(attributes)
        self.calls = []

    def transcribe(self, audio, mime):
        self.calls.append(("transcribe", audio, mime))
        return self.transcripts.pop(0)

    def observe(self, photos):
        self.calls.append(("observe", photos))
        return self.attributes

    def draft(self, transcript, attributes):
        self.calls.append(("draft", transcript, list(attributes)))
        draft = self.drafts.pop(0)
        if isinstance(draft, Exception):
            raise draft
        return draft


def comps_file(tmp_path, rows=0):
    path = tmp_path / "comps.csv"
    columns = ["craft", "material", "size_cm", "price_inr", "source_url", "observed_at",
               "archived_url", "collected_by", "verified_by", "verified_at"]
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for n in range(rows):
            writer.writerow(["basket", "palm leaf", 30, 500 + 50 * n,
                             f"https://shop.example.test/item/{n}", f"2026-11-{n + 1:02d}",
                             f"https://web.archive.org/web/2026/item/{n}", "test", "test2",
                             "2026-12-01"])
    return path


def synthetic_jpeg(size=(64, 48), colour="brown", exif=None):
    """A JPEG made here, not a real photo."""
    output = BytesIO()
    Image.new("RGB", size, colour).save(output, "JPEG", exif=exif or Image.Exif())
    return output.getvalue()


def make_intake(tmp_path, model, rows=0):
    photo = tmp_path / f"{SHA}.jpg"
    photo.write_bytes(synthetic_jpeg())
    intake = Intake(model, comps_file(tmp_path, rows), labour_rate_inr=60, overhead_inr=0)
    intake.add_photo(ARTISAN, SHA, photo)
    return intake


def test_a_complete_voice_note_becomes_a_checked_listing_waiting_for_approval(tmp_path):
    model = FakeModel([COMPLETE])
    intake = make_intake(tmp_path, model)

    reply = intake.hear(ARTISAN, "Synthetic Maker", audio=b"ogg", mime="audio/ogg")

    assert reply.kind == "ready"
    content = reply.content
    assert content.maker_name == "Synthetic Maker" and content.photos == (SHA,)
    assert content.story == "I weave palm leaf baskets. It is round."
    # 120 + 6 h x 60, and too few comparables, so the cost floor only.
    assert (content.price_low_inr, content.price_high_inr, content.price_confidence) == (
        480, 480, "low")
    assert reply.evidence.transcript == TRANSCRIPT
    assert reply.evidence.confirmed_attributes == ("round", "brown")
    [(sent, mime)] = next(call[1] for call in model.calls if call[0] == "observe")
    assert mime == "image/jpeg" and Image.open(BytesIO(sent)).size == (64, 48)

    gate = make_gate()
    submitted = intake.submit(gate, ARTISAN, reply)
    assert gate.state(submitted.version.version_id) == State.PENDING
    assert submitted.buttons.edit


def test_enough_comparables_give_a_band_with_citations(tmp_path):
    intake = make_intake(tmp_path, FakeModel([COMPLETE]), rows=8)

    content = intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg").content

    assert content.price_confidence == "ok"
    # Quartiles 587.5 and 762.5: pricing rounds half to even.
    assert (content.price_low_inr, content.price_high_inr) == (588, 762)
    assert len(content.comps) == 3


def test_one_follow_up_then_the_answer_is_added_to_the_transcript(tmp_path):
    model = FakeModel([BASE, COMPLETE], transcripts=(SHORT,))
    intake = make_intake(tmp_path, model)

    first = intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg")
    assert first.kind == "ask" and first.text == BASE["follow_up_question"]
    assert intake.waiting_for(ARTISAN) == "follow_up"

    second = intake.hear(ARTISAN, "M", text=ANSWER)

    assert second.kind == "ready"
    assert second.evidence.transcript == f"{SHORT}\n{ANSWER}"
    assert model.calls[-1] == ("draft", f"{SHORT}\n{ANSWER}", ["round", "brown"])
    assert [c[0] for c in model.calls].count("observe") == 1


@pytest.mark.parametrize("pending", ["follow_up", "edit"])
def test_photos_sent_after_a_question_start_a_new_item(tmp_path, pending):
    if pending == "follow_up":
        model = FakeModel([BASE, COMPLETE], transcripts=(SHORT, TRANSCRIPT),
                          attributes=("square",))
        intake = make_intake(tmp_path, model)
        assert intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg").kind == "ask"
    else:
        model = FakeModel([COMPLETE, COMPLETE], attributes=("square",))
        intake = make_intake(tmp_path, model)
        model.transcripts.append(TRANSCRIPT)
        first = intake.submit(make_gate(), ARTISAN,
                              intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg"))
        assert intake.start_edit(ARTISAN, first.version.listing_id)
    assert intake.waiting_for(ARTISAN) == pending
    new = tmp_path / f"{'d' * 64}.jpg"
    new.write_bytes(synthetic_jpeg(colour="green"))

    intake.add_photo(ARTISAN, "d" * 64, new)
    reply = intake.hear(ARTISAN, "M", audio=b"o2", mime="audio/ogg")

    assert reply.kind == "ready" and reply.listing_id is None
    assert reply.content.photos == ("d" * 64,)
    assert reply.evidence.transcript == TRANSCRIPT
    last_observed = [c[1] for c in model.calls if c[0] == "observe"][-1]
    assert len(last_observed) == 1


def test_never_a_second_follow_up_and_never_a_guessed_number(tmp_path):
    intake = make_intake(tmp_path, FakeModel([BASE, BASE], transcripts=(SHORT,)))
    intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg")

    reply = intake.hear(ARTISAN, "M", text="I don't know")

    assert reply.kind == "send_again"
    assert "hours" in reply.text and "material cost" in reply.text
    assert reply.content is None and intake.waiting_for(ARTISAN) is None
    assert not intake.has_photos(ARTISAN)


def test_zero_material_cost_is_a_stated_value(tmp_path):
    free = {**COMPLETE, "material_cost_inr": 0}
    said = f"{SHORT} It took 6 hours and the leaf cost 0 rupees, I grow it."
    intake = make_intake(tmp_path, FakeModel([free], transcripts=(said,)))
    reply = intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")

    assert reply.kind == "ready" and reply.content.price_low_inr == 360


@pytest.mark.parametrize("guess", [
    {"hours": 5}, {"material_cost_inr": 100}, {"size_cm": 25}, {"material_cost_inr": 0},
])
def test_a_number_the_artisan_did_not_say_counts_as_missing(tmp_path, guess):
    model = FakeModel([{**COMPLETE, **guess}, {**COMPLETE, **guess}])
    intake = make_intake(tmp_path, model)

    first = intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")
    assert first.kind == "ask" and first.content is None

    second = intake.hear(ARTISAN, "M", text="I am not sure")
    assert second.kind == "send_again" and second.content is None


def test_a_stated_number_may_be_written_differently(tmp_path):
    said = "I weave palm leaf baskets. It is 30.0 cm, took 6 hours, leaf cost 1,200 rupees."
    model = FakeModel([{**COMPLETE, "material_cost_inr": 1200}], transcripts=(said,))

    reply = make_intake(tmp_path, model).hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")

    assert reply.kind == "ready" and reply.content.price_low_inr == 1200 + 360


def test_a_voice_note_without_photos_asks_for_photos(tmp_path):
    model = FakeModel([COMPLETE])
    intake = Intake(model, comps_file(tmp_path), labour_rate_inr=60, overhead_inr=0)

    reply = intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg")

    assert reply.kind == "need_photo" and model.calls == []


def test_a_blocked_listing_reports_the_findings_and_sends_nothing(tmp_path):
    planted = {**COMPLETE, "claims": [{"text": "It is certified.", "source": "ARTISAN_STATED",
                                       "evidence": "I weave palm leaf baskets"}]}
    intake = make_intake(tmp_path, FakeModel([planted]))
    gate = make_gate()

    reply = intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")
    submitted = intake.submit(gate, ARTISAN, reply)

    assert submitted.buttons is None
    assert any("certified" in f for f in submitted.findings)
    assert gate.state(submitted.version.version_id) == State.BLOCKED


def test_edit_appends_to_the_transcript_and_makes_a_new_version(tmp_path):
    renamed = {**COMPLETE, "title": "Round palm leaf basket"}
    model = FakeModel([COMPLETE, renamed], transcripts=(TRANSCRIPT, "Call it round."))
    intake = make_intake(tmp_path, model)
    gate = make_gate()
    first = intake.submit(gate, ARTISAN, intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg"))
    tap = gate.tap(first.buttons.edit, ARTISAN)

    assert intake.start_edit(ARTISAN, tap.listing_id)
    reply = intake.hear(ARTISAN, "M", audio=b"o2", mime="audio/ogg")
    second = intake.submit(gate, ARTISAN, reply)

    assert reply.evidence.transcript == f"{TRANSCRIPT}\nCall it round."
    assert second.version.listing_id == first.version.listing_id
    assert second.version.version == 2
    assert gate.state(first.version.version_id) == State.EDITED
    assert gate.state(second.version.version_id) == State.PENDING
    assert reply.content.photos == (SHA,)


def test_the_model_gets_a_small_metadata_free_jpeg_and_the_original_is_kept(tmp_path):
    exif = Image.Exif()
    exif[Base.Make] = "Synthetic camera"
    exif[Base.GPSInfo] = {GPS.GPSLatitudeRef: "N", GPS.GPSLatitude: (12, 10, 0)}
    big = BytesIO()
    Image.new("RGBA", (4000, 3000), (0, 0, 0, 0)).save(big, "PNG", exif=exif)
    original = tmp_path / f"{'b' * 64}.png"
    original.write_bytes(big.getvalue())
    model = FakeModel([COMPLETE])
    intake = make_intake(tmp_path, model)
    intake.add_photo(ARTISAN, "b" * 64, original)

    assert intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg").kind == "ready"

    sent = next(call[1] for call in model.calls if call[0] == "observe")
    assert [mime for _, mime in sent] == ["image/jpeg", "image/jpeg"]
    with Image.open(BytesIO(sent[1][0])) as copy:
        assert copy.format == "JPEG" and copy.size == (1024, 768)
        assert not copy.getexif() and "exif" not in copy.info
        assert min(copy.getpixel((10, 10))) > 240  # transparency on white
    assert sum(len(data) for data, _ in sent) < 1_000_000
    assert original.read_bytes() == big.getvalue()


def test_an_unreadable_photo_is_an_error_not_a_crash(tmp_path):
    model = FakeModel([COMPLETE])
    intake = make_intake(tmp_path, model)
    broken = tmp_path / f"{'c' * 64}.jpg"
    broken.write_bytes(b"\xff\xd8\xffsynthetic broken jpeg")
    intake.add_photo(ARTISAN, "c" * 64, broken)

    reply = intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")

    assert reply.kind == "error" and "observe" not in [c[0] for c in model.calls]


def test_edit_waits_until_an_open_follow_up_is_answered(tmp_path):
    model = FakeModel([COMPLETE, BASE, COMPLETE], transcripts=(TRANSCRIPT, SHORT))
    intake = make_intake(tmp_path, model)
    gate = make_gate()
    first = intake.submit(gate, ARTISAN, intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg"))
    intake.add_photo(ARTISAN, SHA, tmp_path / f"{SHA}.jpg")
    assert intake.hear(ARTISAN, "M", audio=b"o2", mime="audio/ogg").kind == "ask"

    assert not intake.start_edit(ARTISAN, first.version.listing_id)
    assert intake.waiting_for(ARTISAN) == "follow_up"

    answered = intake.hear(ARTISAN, "M", text=ANSWER)
    assert answered.kind == "ready" and answered.listing_id is None
    second = intake.submit(gate, ARTISAN, answered)
    assert second.version.listing_id != first.version.listing_id
    assert gate.state(first.version.version_id) == State.PENDING


def test_edit_is_refused_for_a_listing_this_session_did_not_make(tmp_path):
    intake = make_intake(tmp_path, FakeModel([]))

    assert not intake.start_edit(ARTISAN, 42)


def test_a_model_failure_keeps_the_photos(tmp_path):
    model = FakeModel([COMPLETE])
    model.drafts = [ModelError("boom")]
    intake = make_intake(tmp_path, model)

    reply = intake.hear(ARTISAN, "M", audio=b"o", mime="audio/ogg")

    assert reply.kind == "error" and intake.has_photos(ARTISAN)


def test_read_back_shows_every_published_field_and_labels_the_tamil_aid(tmp_path):
    intake = make_intake(tmp_path, FakeModel([COMPLETE]), rows=8)
    reply = intake.hear(ARTISAN, "Synthetic Maker", audio=b"o", mime="audio/ogg")

    text = "\n".join(read_back(reply, minutes=60))

    content = reply.content
    for value in (content.maker_name, content.title, content.story, content.price_low_inr,
                  content.price_high_inr, content.price_confidence):
        assert str(value) in text
    for claim in content.claims:
        assert claim.text in text and claim.evidence in text
    for comp in content.comps:
        assert comp.source_url in text and comp.observed_at in text and str(comp.price_inr) in text
    assert "round, brown" in text and "approving confirms" in text.lower()
    assert ("Price inputs: craft basket, material palm leaf, size 30 cm, 6 hours at 60 rupees "
            "an hour (assumed rate), material 120 rupees, overhead 0 rupees (assumed): "
            "cost floor 480 rupees") in text
    assert "பனை ஓலை கூடை" in text and "not approved" in text.lower()


def test_a_low_confidence_read_back_says_cost_floor_only(tmp_path):
    reply = make_intake(tmp_path, FakeModel([COMPLETE])).hear(ARTISAN, "M", audio=b"o",
                                                              mime="audio/ogg")

    assert "cost floor only" in "\n".join(read_back(reply, minutes=60))


def test_long_messages_are_split_under_the_telegram_limit():
    text = "\n".join(f"line {n} " + "x" * 50 for n in range(200)) + "\n" + "y" * 5000

    parts = split_message(text)

    assert all(len(part) <= 4096 for part in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_an_undecodable_photo_is_dropped_so_a_replacement_works(tmp_path):
    model = FakeModel([COMPLETE])
    intake = make_intake(tmp_path, model)
    whole = synthetic_jpeg((640, 480), "green")
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(whole[: len(whole) // 2])
    intake.add_photo(ARTISAN, "b" * 64, broken)

    refused = intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg")

    assert refused.kind == "error" and "photo 2" in refused.text
    assert "send it again" in refused.text.lower() and model.calls == []

    replacement = tmp_path / "replacement.jpg"
    replacement.write_bytes(whole)
    intake.add_photo(ARTISAN, "c" * 64, replacement)
    reply = intake.hear(ARTISAN, "M", audio=b"ogg", mime="audio/ogg")

    assert reply.kind == "ready" and reply.content.photos == (SHA, "c" * 64)
