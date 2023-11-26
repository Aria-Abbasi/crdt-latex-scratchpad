"""Configuration, dotenv parsing, rate limiting and log formatting."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from server.config import Settings
from server.env import load_dotenv, parse_env
from server.errors import ConfigurationError
from server.limits import TokenBucket
from server.logging_setup import JsonFormatter, TextFormatter, configure_logging, get_logger


def test_defaults_are_safe_for_local_development() -> None:
    settings = Settings.from_env({})
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.database_url == "sqlite:///./scratchpad.db"
    assert settings.is_sqlite
    assert settings.room_token == ""
    assert settings.snapshot_debounce_ms == 2000
    assert settings.max_frame_bytes == 262144
    assert settings.cors_origins == ("http://localhost:3000", "http://127.0.0.1:3000")


def test_every_environment_variable_is_honoured(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {
            "HOST": "0.0.0.0",
            "PORT": "9001",
            "DATABASE_URL": f"sqlite:///{tmp_path / 'x.db'}",
            "CORS_ORIGINS": "https://notes.example, https://notes.example/",
            "ROOM_TOKEN": "s3cret-token",
            "SNAPSHOT_DEBOUNCE_MS": "250",
            "SNAPSHOT_MAX_DELAY_MS": "1000",
            "SNAPSHOT_RETENTION": "7",
            "MAX_FRAME_BYTES": "4096",
            "MAX_FRAMES_PER_SECOND": "30",
            "MAX_ROOM_CLIENTS": "4",
            "MAX_SNAPSHOT_BYTES": "8192",
            "LOG_LEVEL": "debug",
            "LOG_FORMAT": "JSON",
        }
    )
    assert (settings.host, settings.port) == ("0.0.0.0", 9001)
    assert settings.cors_origins == ("https://notes.example",)
    assert settings.room_token == "s3cret-token"
    assert settings.debounce_seconds == pytest.approx(0.25)
    assert settings.max_delay_seconds == pytest.approx(1.0)
    assert settings.snapshot_retention == 7
    assert settings.max_frames_per_second == 30
    assert settings.max_room_clients == 4
    assert settings.log_level == "DEBUG"
    assert settings.log_format == "json"


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"PORT": "not-a-port"}, "PORT"),
        ({"PORT": "70000"}, "PORT"),
        ({"SNAPSHOT_DEBOUNCE_MS": "10"}, "SNAPSHOT_DEBOUNCE_MS"),
        ({"SNAPSHOT_DEBOUNCE_MS": "500", "SNAPSHOT_MAX_DELAY_MS": "100"}, "SNAPSHOT_MAX_DELAY_MS"),
        ({"DATABASE_URL": "mysql://db/x"}, "DATABASE_URL"),
        ({"DATABASE_URL": "sqlite:x.db"}, "DATABASE_URL"),
        ({"CORS_ORIGINS": "ftp://bad"}, "CORS"),
        ({"CORS_ORIGINS": " , "}, "CORS"),
        ({"ROOM_TOKEN": "short"}, "ROOM_TOKEN"),
        ({"LOG_LEVEL": "LOUD"}, "LOG_LEVEL"),
        ({"LOG_FORMAT": "xml"}, "LOG_FORMAT"),
        ({"MAX_FRAME_BYTES": "10"}, "MAX_FRAME_BYTES"),
        ({"MAX_SNAPSHOT_BYTES": "1024"}, "MAX_SNAPSHOT_BYTES"),
    ],
)
def test_invalid_configuration_is_rejected(values: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        Settings.from_env(values)
    assert message in str(excinfo.value)


def test_database_display_redacts_passwords() -> None:
    settings = Settings.from_env(
        {"DATABASE_URL": "postgresql+psycopg://user:supersecret@db:5432/app"}
    )
    assert settings.database_display == "postgresql+psycopg://user:***@db:5432/app"
    assert "supersecret" not in settings.database_display


def test_sqlite_path_handling(tmp_path: Path) -> None:
    settings = Settings.from_env({"DATABASE_URL": f"sqlite:///{tmp_path / 'nested' / 'db.sqlite'}"})
    assert settings.sqlite_path == tmp_path / "nested" / "db.sqlite"
    assert Settings.from_env({"DATABASE_URL": "sqlite:///:memory:"}).sqlite_path is None
    assert not Settings.from_env(
        {"DATABASE_URL": "postgresql+psycopg://u:p@localhost/db"}
    ).is_sqlite


def test_parse_env_supports_quotes_comments_and_export() -> None:
    parsed = parse_env(
        """
        # a comment
        PLAIN=value
        export EXPORTED=yes
        QUOTED="two words"
        SINGLE='hash # inside'
        COMMENTED=value # trailing comment
        """
    )
    assert parsed == {
        "PLAIN": "value",
        "EXPORTED": "yes",
        "QUOTED": "two words",
        "SINGLE": "hash # inside",
        "COMMENTED": "value",
    }


@pytest.mark.parametrize("text", ["NO_EQUALS", "=empty-key", "BAD KEY=value"])
def test_parse_env_rejects_malformed_lines(text: str) -> None:
    with pytest.raises(ValueError):
        parse_env(text)


def test_load_dotenv_never_overrides_and_ignores_missing_files(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("ALREADY_SET=from-file\nFRESH=loaded\n", encoding="utf-8")
    env = {"ALREADY_SET": "from-process"}
    assert load_dotenv(path, env) == 1
    assert env == {"ALREADY_SET": "from-process", "FRESH": "loaded"}
    assert load_dotenv(tmp_path / "missing.env", env) == 0


def test_token_bucket_allows_a_burst_then_refills() -> None:
    bucket = TokenBucket(rate=2.0, capacity=3.0, now=100.0)
    assert all(bucket.take(now=100.0) for _ in range(3))
    assert bucket.take(now=100.0) is False
    assert bucket.retry_after(now=100.0) == pytest.approx(0.5)
    assert bucket.take(now=100.5) is True
    assert bucket.retry_after(now=100.5) == pytest.approx(0.5)
    assert bucket.take(now=101.0) is True
    assert bucket.take(now=101.0) is False


@pytest.mark.parametrize(("rate", "capacity"), [(0, 1), (1, 0), (-1, 1)])
def test_token_bucket_rejects_invalid_parameters(rate: float, capacity: float) -> None:
    with pytest.raises(ValueError):
        TokenBucket(rate=rate, capacity=capacity)


def test_json_formatter_promotes_structured_fields() -> None:
    record = logging.LogRecord("scratchpad.test", logging.INFO, __file__, 10, "hello %s", ("room",), None)
    record.room = "abc"
    record.seq = 4
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "hello room"
    assert payload["level"] == "INFO"
    assert payload["room"] == "abc"
    assert payload["seq"] == 4


def test_text_formatter_appends_extras() -> None:
    record = logging.LogRecord("scratchpad.test", logging.WARNING, __file__, 10, "warn", (), None)
    record.room = "abc"
    rendered = TextFormatter().format(record)
    assert "warn" in rendered
    assert "room=abc" in rendered


def test_configure_logging_installs_a_single_handler() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", "json", stream=stream)
    get_logger("config-test").info("configured", extra={"k": "v"})
    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert json.loads(stream.getvalue())["k"] == "v"
