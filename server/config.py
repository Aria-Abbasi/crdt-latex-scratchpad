"""Environment driven configuration with strict validation.

Every value has a safe local default so a fresh clone runs without a .env file.
Configuration mistakes raise ConfigurationError at start-up instead of failing
in the middle of a collaborative session.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from server.errors import ConfigurationError

DEFAULT_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")
SUPPORTED_DATABASE_SCHEMES = ("sqlite", "postgresql+psycopg")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("json", "text")


def _int(env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum or value > maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    raw = env.get(name)
    if raw is None:
        return default
    return raw.strip()


def _origins(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get("CORS_ORIGINS")
    if raw is None or raw.strip() == "":
        return DEFAULT_ORIGINS
    origins: list[str] = []
    for item in raw.split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if not origin.startswith(("http://", "https://")):
            raise ConfigurationError(f"CORS origin must be http(s): {origin!r}")
        if origin not in origins:
            origins.append(origin)
    if not origins:
        raise ConfigurationError("CORS_ORIGINS must contain at least one origin")
    return tuple(origins)


def _database_url(env: Mapping[str, str]) -> str:
    url = _text(env, "DATABASE_URL", "sqlite:///./scratchpad.db")
    if not url:
        raise ConfigurationError("DATABASE_URL must not be empty")
    scheme = urlsplit(url).scheme
    if scheme not in SUPPORTED_DATABASE_SCHEMES:
        supported = ", ".join(SUPPORTED_DATABASE_SCHEMES)
        raise ConfigurationError(f"DATABASE_URL scheme {scheme!r} is not supported ({supported})")
    if scheme == "sqlite" and "///" not in url:
        raise ConfigurationError("SQLite DATABASE_URL must look like sqlite:///./file.db")
    return url


def _log_level(env: Mapping[str, str]) -> str:
    value = _text(env, "LOG_LEVEL", "INFO").upper()
    if value not in LOG_LEVELS:
        raise ConfigurationError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
    return value


def _log_format(env: Mapping[str, str]) -> str:
    value = _text(env, "LOG_FORMAT", "text").lower()
    if value not in LOG_FORMATS:
        raise ConfigurationError("LOG_FORMAT must be 'json' or 'text'")
    return value


def _room_token(env: Mapping[str, str]) -> str:
    token = env.get("ROOM_TOKEN", "").strip()
    if token and (len(token) < 8 or len(token) > 256):
        raise ConfigurationError("ROOM_TOKEN must be empty or between 8 and 256 characters")
    return token


@dataclass(frozen=True, slots=True)
class Settings:
    host: str
    port: int
    database_url: str
    cors_origins: tuple[str, ...]
    room_token: str
    snapshot_debounce_ms: int
    snapshot_max_delay_ms: int
    snapshot_retention: int
    max_frame_bytes: int
    max_frames_per_second: int
    max_room_clients: int
    max_snapshot_bytes: int
    log_level: str
    log_format: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ
        debounce = _int(env, "SNAPSHOT_DEBOUNCE_MS", 2000, 50, 60_000)
        max_delay = _int(env, "SNAPSHOT_MAX_DELAY_MS", 15_000, debounce, 600_000)
        max_frame = _int(env, "MAX_FRAME_BYTES", 262_144, 1_024, 67_108_864)
        settings = cls(
            host=_text(env, "HOST", "127.0.0.1") or "127.0.0.1",
            port=_int(env, "PORT", 8000, 1, 65_535),
            database_url=_database_url(env),
            cors_origins=_origins(env),
            room_token=_room_token(env),
            snapshot_debounce_ms=debounce,
            snapshot_max_delay_ms=max_delay,
            snapshot_retention=_int(env, "SNAPSHOT_RETENTION", 50, 1, 1_000),
            max_frame_bytes=max_frame,
            max_frames_per_second=_int(env, "MAX_FRAMES_PER_SECOND", 120, 1, 10_000),
            max_room_clients=_int(env, "MAX_ROOM_CLIENTS", 32, 1, 1_000),
            max_snapshot_bytes=_int(env, "MAX_SNAPSHOT_BYTES", 67_108_864, max_frame, 1_073_741_824),
            log_level=_log_level(env),
            log_format=_log_format(env),
        )
        return settings

    @property
    def is_sqlite(self) -> bool:
        return urlsplit(self.database_url).scheme == "sqlite"

    @property
    def sqlite_path(self) -> Path | None:
        if not self.is_sqlite:
            return None
        raw = self.database_url.split("///", 1)[1]
        if raw in {"", ":memory:"}:
            return None
        return Path(raw)

    @property
    def debounce_seconds(self) -> float:
        return self.snapshot_debounce_ms / 1000.0

    @property
    def max_delay_seconds(self) -> float:
        return self.snapshot_max_delay_ms / 1000.0

    @property
    def database_display(self) -> str:
        parts = urlsplit(self.database_url)
        if parts.password:
            netloc = f"{parts.username}:***@{parts.hostname}"
            if parts.port:
                netloc += f":{parts.port}"
            parts = parts._replace(netloc=netloc)
        return urlunsplit(parts)
