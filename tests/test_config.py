from pathlib import Path

import pytest

from shilpsaathi.config import ConfigError, database_path, load_config

TOKEN = "123456:FAKE-token-for-tests"


def test_loads_token_allowlist_and_media_dir():
    config = load_config(
        {
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "ARTISAN_TELEGRAM_IDS": "111, 222,",
            "MEDIA_DIR": "somewhere/media",
        }
    )

    assert config.telegram_bot_token == TOKEN
    assert config.artisan_ids == frozenset({111, 222})
    assert config.media_dir == Path("somewhere/media")


def test_allowlist_is_empty_and_media_dir_defaults_when_unset():
    config = load_config({"TELEGRAM_BOT_TOKEN": TOKEN})

    assert config.artisan_ids == frozenset()
    assert config.media_dir == Path("var/media")


@pytest.mark.parametrize("env", [{}, {"TELEGRAM_BOT_TOKEN": "  "}])
def test_missing_token_names_the_variable(env):
    with pytest.raises(ConfigError, match="TELEGRAM_BOT_TOKEN"):
        load_config(env)


def test_bad_allowlist_error_does_not_echo_the_value():
    # A secret pasted into the wrong variable must not reach the terminal.
    with pytest.raises(ConfigError) as caught:
        load_config({"TELEGRAM_BOT_TOKEN": TOKEN, "ARTISAN_TELEGRAM_IDS": TOKEN})

    assert "ARTISAN_TELEGRAM_IDS" in str(caught.value)
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_config_repr_hides_the_token():
    assert TOKEN not in repr(load_config({"TELEGRAM_BOT_TOKEN": TOKEN}))


def test_gate_settings_have_local_defaults():
    config = load_config({"TELEGRAM_BOT_TOKEN": TOKEN})

    assert config.db_path == Path("var/shilpsaathi.db")
    assert config.public_base_url == "http://127.0.0.1:8000"
    assert config.approval_ttl_minutes == 24 * 60


def test_gate_settings_can_be_changed():
    config = load_config(
        {
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "DB_PATH": "elsewhere/g.db",
            "PUBLIC_BASE_URL": "https://example.test/",
            "APPROVAL_TTL_MINUTES": "2",
        }
    )

    assert config.db_path == Path("elsewhere/g.db")
    assert config.public_base_url == "https://example.test"
    assert config.approval_ttl_minutes == 2


@pytest.mark.parametrize("bad", ["0", "-5", "soon", "1.5"])
def test_approval_time_limit_must_be_a_positive_whole_number(bad):
    with pytest.raises(ConfigError, match="APPROVAL_TTL_MINUTES") as caught:
        load_config({"TELEGRAM_BOT_TOKEN": TOKEN, "APPROVAL_TTL_MINUTES": bad})

    assert caught.value.__cause__ is None


@pytest.mark.parametrize("bad", ["example.test", "ftp://example.test", TOKEN])
def test_public_base_url_must_be_a_web_address(bad):
    with pytest.raises(ConfigError, match="PUBLIC_BASE_URL") as caught:
        load_config({"TELEGRAM_BOT_TOKEN": TOKEN, "PUBLIC_BASE_URL": bad})

    assert bad not in str(caught.value)


def test_the_web_page_finds_the_database_without_a_bot_token():
    assert database_path({}) == Path("var/shilpsaathi.db")
    assert database_path({"DB_PATH": "x.db"}) == Path("x.db")


GEMINI_KEY = "AIza-FAKE-gemini-key"


def test_ai_settings_default_to_off_and_documented_assumptions():
    config = load_config({"TELEGRAM_BOT_TOKEN": TOKEN})

    assert config.gemini_api_key == ""
    assert config.gemini_model == "gemini-3.5-flash-lite"
    assert config.comps_path == Path("data/comps.csv")
    assert (config.labour_rate_inr, config.overhead_inr) == (60, 0)


def test_ai_settings_can_be_changed_and_the_key_stays_hidden():
    config = load_config({
        "TELEGRAM_BOT_TOKEN": TOKEN, "GEMINI_API_KEY": f" {GEMINI_KEY} ",
        "GEMINI_MODEL": "gemini-x", "COMPS_PATH": "c.csv",
        "LABOUR_RATE_INR": "75.5", "OVERHEAD_INR": "20",
    })

    assert config.gemini_api_key == GEMINI_KEY and GEMINI_KEY not in repr(config)
    assert (config.gemini_model, config.comps_path) == ("gemini-x", Path("c.csv"))
    assert (config.labour_rate_inr, config.overhead_inr) == (75.5, 20)


@pytest.mark.parametrize("name", ["LABOUR_RATE_INR", "OVERHEAD_INR"])
@pytest.mark.parametrize("bad", ["-1", "lots", "nan", "inf", GEMINI_KEY])
def test_cost_settings_must_be_non_negative_numbers(name, bad):
    with pytest.raises(ConfigError, match=name) as caught:
        load_config({"TELEGRAM_BOT_TOKEN": TOKEN, name: bad})

    assert bad not in str(caught.value) and caught.value.__cause__ is None
