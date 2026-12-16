"""Groq as a second model provider, and the choice of which one answers.

Gemini goes first. Each step that it cannot answer (rate limit, overload, time limit, unusable
answer) is asked again of Groq, so one busy service does not lose the artisan's message.
"""

import base64
import json
import logging
import time

import httpx

from shilpsaathi import agents
from shilpsaathi.agents import Draft, GeminiModel, Model, ModelError

log = logging.getLogger(__name__)
API = "https://api.groq.com/openai/v1"
SPEECH_MODEL = "whisper-large-v3"
VISION_MODEL = "qwen/qwen3.8-27b"
DRAFT_MODEL = "openai/gpt-oss-120b"
IMAGES_PER_REQUEST = 3  # Groq's limit for the vision model
ATTEMPTS = 3
MAX_WAIT_SECONDS = 30
_EXTENSIONS = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/mp4": "m4a"}


class GroqModel:
    def __init__(self, api_key: str, client: httpx.Client | None = None, sleep=time.sleep):
        self._key = api_key
        self._client = client if client is not None else httpx.Client()
        self._sleep = sleep

    def __repr__(self) -> str:
        return "GroqModel()"

    def transcribe(self, audio: bytes, mime: str) -> str:
        name = f"note.{_EXTENSIONS.get(mime, 'ogg')}"
        out = self._post("/audio/transcriptions", files={"file": (name, audio, mime)},
                         data={"model": SPEECH_MODEL, "temperature": "0"})
        text = out.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ModelError("Groq gave no transcript")
        return text.strip()

    def observe(self, photos: list[tuple[bytes, str]]) -> list[str]:
        attributes = []
        for start in range(0, len(photos), IMAGES_PER_REQUEST):
            parts = [{"type": "text", "text": "Photos of the item follow."}]
            for data, mime in photos[start:start + IMAGES_PER_REQUEST]:
                url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            seen = self._ask(VISION_MODEL, agents._OBSERVE, parts, agents._Observation,
                             reasoning_effort="none")
            attributes += [a.strip() for a in seen.attributes if a.strip()]
        return list(dict.fromkeys(attributes))

    def draft(self, transcript: str, attributes: list[str]) -> Draft:
        data = json.dumps({"transcript": transcript, "attributes": attributes}, ensure_ascii=False)
        return self._ask(DRAFT_MODEL, agents._DRAFT, data, Draft)

    def _ask(self, model, instruction, content, schema, **extra):
        system = (f"{instruction}\nAnswer with one JSON object matching this JSON Schema:\n"
                  f"{json.dumps(schema.model_json_schema())}")
        body = {"model": model, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": content}], **extra}
        for _ in range(2):  # one retry
            out = self._post("/chat/completions", json=body)
            try:
                return schema.model_validate_json(out["choices"][0]["message"]["content"] or "")
            except (KeyError, IndexError, TypeError, ValueError):
                pass
        raise ModelError("Groq gave no answer in the expected form")

    def _post(self, path: str, **request) -> dict:
        headers = {"Authorization": f"Bearer {self._key}"}
        for attempt in range(1, ATTEMPTS + 1):
            try:
                response = self._client.post(API + path, headers=headers,
                                             timeout=agents.TIMEOUT_MS / 1000, **request)
                if response.status_code in (429, 500, 502, 503) and attempt < ATTEMPTS:
                    self._sleep(_wait(response))
                    continue
                if response.status_code != 200:
                    reason = self._scrub(response.text)[:200]
                    raise ModelError(f"Groq answered {response.status_code}: {reason}")
                return response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise ModelError(
                    f"Groq request failed: {type(error).__name__}: {self._scrub(str(error))[:200]}"
                ) from None

    def _scrub(self, message: str) -> str:
        return message.replace(self._key, "<redacted>") if self._key else message


def _wait(response: httpx.Response) -> float:
    try:
        seconds = float(response.headers.get("retry-after", 5))
    except ValueError:
        seconds = 5
    return max(0, min(seconds, MAX_WAIT_SECONDS))


class FallbackModel:
    def __init__(self, primary: Model, backup: Model):
        self._primary = primary
        self._backup = backup

    def transcribe(self, audio: bytes, mime: str) -> str:
        return self._try("transcribe", audio, mime)

    def observe(self, photos: list[tuple[bytes, str]]) -> list[str]:
        return self._try("observe", photos)

    def draft(self, transcript: str, attributes: list[str]) -> Draft:
        return self._try("draft", transcript, attributes)

    def _try(self, step: str, *args):
        try:
            return getattr(self._primary, step)(*args)
        except ModelError as error:
            log.warning("%s: first provider failed, using the backup: %s", step, error)
            return getattr(self._backup, step)(*args)


def build_model(config) -> Model | None:
    """Gemini with Groq behind it, or whichever one has a key, or none."""
    groq = GroqModel(config.groq_api_key) if config.groq_api_key else None
    gemini = None
    if config.gemini_api_key:
        gemini = GeminiModel(config.gemini_api_key, config.gemini_model,
                             has_backup=groq is not None)
    if gemini and groq:
        return FallbackModel(gemini, groq)
    return gemini or groq
