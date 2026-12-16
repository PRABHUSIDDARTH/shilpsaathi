"""Groq adapter and the Gemini-to-Groq fallback. No network, no key."""

import json

import httpx
import pytest

from shilpsaathi import agents
from shilpsaathi.agents import Draft, GeminiModel, ModelError
from shilpsaathi.agents.providers import FallbackModel, GroqModel, build_model
from shilpsaathi.config import load_config

KEY = "gsk_FAKE-key-for-tests"
DRAFT = {"title": "Stand", "claims": [
    {"text": "It is a stand.", "source": "ARTISAN_STATED", "evidence": "a stand"}]}


def groq(*replies):
    """A GroqModel over a fake transport, with the requests it sent and the waits it made."""
    queue, requests, waits = list(replies), [], []

    def handle(request):
        requests.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return GroqModel(KEY, client=client, sleep=waits.append), requests, waits


def said(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def test_transcribe_uses_whisper_and_lets_it_detect_the_language():
    model, requests, _ = groq(httpx.Response(200, json={"text": " வணக்கம் "}))

    assert model.transcribe(b"OggS", "audio/ogg") == "வணக்கம்"
    body = requests[0].content
    assert requests[0].url.path.endswith("/audio/transcriptions")
    assert b"whisper-large-v3" in body and b'filename="note.ogg"' in body
    assert b'name="language"' not in body  # Tamil or English


def test_photos_are_sent_three_at_a_time_and_attributes_are_merged():
    model, requests, _ = groq(said('{"attributes": ["black", "steel"]}'),
                              said('{"attributes": ["steel", " hinge "]}'))

    attributes = model.observe([(b"jpg", "image/jpeg")] * 4)

    assert attributes == ["black", "steel", "hinge"]
    images = [
        sum(p["type"] == "image_url" for p in json.loads(r.content)["messages"][1]["content"])
        for r in requests
    ]
    assert images == [3, 1]


def test_draft_is_validated_and_asked_again_once_when_malformed():
    model, requests, _ = groq(said('{"title": ""}'), said(json.dumps(DRAFT)))

    draft = model.draft("a stand", ["black"])

    assert isinstance(draft, Draft) and draft.title == "Stand"
    system = json.loads(requests[0].content)["messages"][0]["content"]
    assert agents._DRAFT in system and '"tamil_summary"' in system
    assert len(requests) == 2


def test_a_rate_limit_is_waited_out_with_a_cap():
    model, _, waits = groq(httpx.Response(429, headers={"retry-after": "7"}),
                           httpx.Response(429, headers={"retry-after": "900"}),
                           said(json.dumps(DRAFT)))

    assert model.draft("a stand", []).title == "Stand"
    assert waits == [7, 30]


@pytest.mark.parametrize("replies", [
    [httpx.Response(401, text=f"bad key {KEY}")],
    [httpx.ConnectError(f"refused {KEY}")],
    [httpx.Response(429)] * 3,
    [httpx.Response(200, json={"unexpected": True})],
])
def test_failures_become_model_errors_without_the_key(replies):
    model, _, _ = groq(*replies)

    with pytest.raises(ModelError) as error:
        model.transcribe(b"OggS", "audio/ogg")

    assert KEY not in str(error.value) and KEY not in repr(model)


class Stub:
    def __init__(self, name, fail=False):
        self.name, self.fail, self.calls = name, fail, []

    def _answer(self, method):
        self.calls.append(method)
        if self.fail:
            raise ModelError(f"{self.name} 503")
        return self.name

    def transcribe(self, audio, mime):
        return self._answer("transcribe")

    def observe(self, photos):
        return self._answer("observe")

    def draft(self, transcript, attributes):
        return self._answer("draft")


def test_the_backup_is_only_used_when_the_primary_fails():
    primary, backup = Stub("gemini"), Stub("groq")

    assert FallbackModel(primary, backup).transcribe(b"", "audio/ogg") == "gemini"
    assert backup.calls == []


def test_each_step_falls_back_on_its_own():
    primary, backup = Stub("gemini", fail=True), Stub("groq")
    model = FallbackModel(primary, backup)

    assert model.transcribe(b"", "audio/ogg") == "groq"
    assert model.observe([]) == "groq"
    assert model.draft("t", []) == "groq"
    assert primary.calls == backup.calls == ["transcribe", "observe", "draft"]


def test_when_both_fail_the_error_reaches_the_caller():
    with pytest.raises(ModelError):
        FallbackModel(Stub("gemini", True), Stub("groq", True)).draft("t", [])


def test_gemini_requests_have_a_time_limit(monkeypatch):
    made = {}
    monkeypatch.setattr(agents.genai, "Client", lambda **kwargs: made.update(kwargs))

    GeminiModel("AIza-FAKE")

    assert made["http_options"].timeout == 30_000


@pytest.mark.parametrize("env,expected", [
    ({}, type(None)),
    ({"GEMINI_API_KEY": "AIza-FAKE"}, GeminiModel),
    ({"GROQ_API_KEY": KEY}, GroqModel),
    ({"GEMINI_API_KEY": "AIza-FAKE", "GROQ_API_KEY": KEY}, FallbackModel),
])
def test_the_keys_that_are_set_choose_the_model(env, expected):
    config = load_config({"TELEGRAM_BOT_TOKEN": "1:FAKE", **env})

    assert type(build_model(config)) is expected
    assert KEY not in repr(config)


class Busy:
    """A google-genai client that is always overloaded, counting what was asked."""

    def __init__(self):
        self.calls = 0
        self.models = self

    def generate_content(self, **request):
        self.calls += 1
        raise RuntimeError("503 UNAVAILABLE")


@pytest.mark.parametrize("has_backup,step,tries", [
    (True, lambda m: m.observe([]), 1),
    (True, lambda m: m.draft("t", []), 1),
    (True, lambda m: m.transcribe(b"", "audio/ogg"), 2),  # the backup hears Tamil far worse
    (False, lambda m: m.observe([]), 2),
    (False, lambda m: m.draft("t", []), 2),
])
def test_gemini_does_not_retry_a_step_the_backup_does_nearly_as_well(has_backup, step, tries):
    busy = Busy()

    with pytest.raises(ModelError):
        step(GeminiModel("AIza-FAKE", client=busy, has_backup=has_backup))

    assert busy.calls == tries


def test_gemini_gives_up_sooner_when_there_is_a_backup(monkeypatch):
    made = {}
    monkeypatch.setattr(agents.genai, "Client", lambda **kwargs: made.update(kwargs))
    config = load_config({"TELEGRAM_BOT_TOKEN": "1:FAKE", "GEMINI_API_KEY": "AIza-FAKE",
                          "GROQ_API_KEY": KEY})

    build_model(config)

    assert made["http_options"].timeout == 15_000
