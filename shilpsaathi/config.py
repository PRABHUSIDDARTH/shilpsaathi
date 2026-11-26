"""Settings read from the environment. Error messages never include a variable's value."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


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


def database_path(env: Mapping[str, str]) -> Path:
    """Read on its own so that the web page can run without the bot token."""
    return Path(env.get("DB_PATH", "").strip() or Config.db_path)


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

    media_dir = Path(env.get("MEDIA_DIR", "").strip() or "var/media")
    base_url = env.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or Config.public_base_url
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("PUBLIC_BASE_URL must start with http:// or https://.")

    raw_ttl = env.get("APPROVAL_TTL_MINUTES", "").strip()
    try:
        ttl = int(raw_ttl) if raw_ttl else Config.approval_ttl_minutes
    except ValueError:
        ttl = 0
    if ttl <= 0:
        raise ConfigError("APPROVAL_TTL_MINUTES must be a whole number above 0.")

    return Config(token, artisan_ids, media_dir, database_path(env), base_url, ttl)
