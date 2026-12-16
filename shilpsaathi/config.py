"""Settings read from the environment. Error messages never include a variable's value."""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MEDIA_DIR = Path("var/media")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str = field(repr=False)
    artisan_ids: frozenset[int]
    media_dir: Path
    db_path: Path = Path("var/shilpsaathi.db")
    public_base_url: str = "http://127.0.0.1:8000"
    approval_ttl_minutes: int = 24 * 60
    # Without a Gemini key the bot keeps the M1 behaviour and AI intake is off.
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-3.5-flash-lite"
    # Backup for Gemini; used on its own when there is no Gemini key.
    groq_api_key: str = field(default="", repr=False)
    comps_path: Path = Path("data/comps.csv")
    labour_rate_inr: float = 60  # assumption, to be replaced with the artisan's own rate
    overhead_inr: float = 0  # assumption, to be replaced


def database_path(env: Mapping[str, str]) -> Path:
    """Read on its own so that the web page can run without the bot token."""
    return Path(env.get("DB_PATH", "").strip() or Config.db_path)


def media_path(env: Mapping[str, str]) -> Path:
    return Path(env.get("MEDIA_DIR", "").strip() or DEFAULT_MEDIA_DIR)


def public_url(env: Mapping[str, str]) -> str:
    url = env.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or Config.public_base_url
    if not url.startswith(("http://", "https://")):
        raise ConfigError("PUBLIC_BASE_URL must start with http:// or https://.")
    return url


def load_config(env: Mapping[str, str]) -> Config:
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("TELEGRAM_BOT_TOKEN is not set. See .env.example.")

    raw_ids = env.get("ARTISAN_TELEGRAM_IDS", "")
    try:
        artisan_ids = frozenset(int(part) for part in raw_ids.split(",") if part.strip())
    except ValueError:
        raise ConfigError(
            "ARTISAN_TELEGRAM_IDS must be comma-separated numbers. See .env.example."
        ) from None

    media_dir = media_path(env)
    base_url = public_url(env)

    raw_ttl = env.get("APPROVAL_TTL_MINUTES", "").strip()
    try:
        ttl = int(raw_ttl) if raw_ttl else Config.approval_ttl_minutes
    except ValueError:
        ttl = 0
    if ttl <= 0:
        raise ConfigError("APPROVAL_TTL_MINUTES must be a whole number above 0.")

    return Config(
        token,
        artisan_ids,
        media_dir,
        database_path(env),
        base_url,
        ttl,
        gemini_api_key=env.get("GEMINI_API_KEY", "").strip(),
        gemini_model=env.get("GEMINI_MODEL", "").strip() or Config.gemini_model,
        comps_path=Path(env.get("COMPS_PATH", "").strip() or Config.comps_path),
        labour_rate_inr=_amount(env, "LABOUR_RATE_INR", Config.labour_rate_inr),
        overhead_inr=_amount(env, "OVERHEAD_INR", Config.overhead_inr),
        groq_api_key=env.get("GROQ_API_KEY", "").strip(),
    )


def _amount(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not math.isfinite(value) or value < 0:
        raise ConfigError(f"{name} must be a number of rupees, 0 or more.")
    return int(value) if value.is_integer() else value
