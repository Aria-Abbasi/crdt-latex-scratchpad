"""Validation helpers shared by the HTTP API and the WebSocket relay.

Room identifiers become part of URLs and are also the primary key in storage,
so they are restricted to a conservative ASCII alphabet. Dots are allowed only
inside the identifier, never as a path traversal segment.
"""

from __future__ import annotations

import hmac
import re
import secrets
from collections.abc import Callable

from server.errors import InvalidRoomId

ROOM_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
WHITESPACE = re.compile(r"\s+")
MAX_TITLE_LENGTH = 160
MAX_LABEL_LENGTH = 120
MAX_ROOM_ID_LENGTH = 64
SLUG_ALPHABET = re.compile(r"[^a-z0-9]+")


def validate_room_id(raw: str) -> str:
    if not isinstance(raw, str):
        raise InvalidRoomId("room id must be a string")
    candidate = raw.strip()
    if not candidate or len(candidate) > MAX_ROOM_ID_LENGTH:
        raise InvalidRoomId("room id must be between 1 and 64 characters")
    if not ROOM_ID_PATTERN.fullmatch(candidate):
        raise InvalidRoomId(
            "room id may contain letters, digits, dots, underscores and hyphens "
            "and must start with a letter or digit"
        )
    if ".." in candidate or candidate.endswith("."):
        raise InvalidRoomId("room id must not contain path traversal segments")
    return candidate


def normalize_title(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("title must be a string")
    cleaned = CONTROL_CHARACTERS.sub("", raw).strip()
    cleaned = WHITESPACE.sub(" ", cleaned)
    if not cleaned:
        raise ValueError("title must not be empty")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise ValueError(f"title must be at most {MAX_TITLE_LENGTH} characters")
    return cleaned


def title_from_room_id(room_id: str) -> str:
    words = room_id.replace("_", "-").replace(".", "-").split("-")
    title = " ".join(part.capitalize() for part in words if part)
    return title or room_id


def normalize_label(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = CONTROL_CHARACTERS.sub("", raw).strip()
    cleaned = WHITESPACE.sub(" ", cleaned)
    if not cleaned:
        return None
    return cleaned[:MAX_LABEL_LENGTH]


def slugify_title(
    title: str, *, rng: Callable[[int], str] | None = None, suffix_length: int = 6
) -> str:
    generator = rng or secrets.token_hex
    slug = SLUG_ALPHABET.sub("-", title.strip().lower()).strip("-")
    slug = slug[:48].strip("-") or "room"
    suffix = generator(suffix_length)
    suffix = SLUG_ALPHABET.sub("", suffix.lower())[:suffix_length]
    if not suffix:
        suffix = "000000"[:suffix_length]
    return f"{slug}-{suffix}"


def token_matches(expected: str, presented: str | None) -> bool:
    if not expected:
        return True
    if not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))
