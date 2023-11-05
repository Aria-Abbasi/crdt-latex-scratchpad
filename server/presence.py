"""Presence derived from y-protocols awareness state.

Awareness state is user supplied JSON, so it is treated as untrusted input:
names are sanitised and length capped, colours must be six digit hex values and
cursor offsets must be non-negative integers. Invalid entries are dropped rather
than failing the whole frame, matching y-protocols behaviour.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_NAME_LENGTH = 64
MAX_CURSOR_OFFSET = 10_000_000
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
PALETTE = (
    "#2563eb",
    "#db2777",
    "#16a34a",
    "#d97706",
    "#7c3aed",
    "#0891b2",
    "#dc2626",
    "#4d7c0f",
)


@dataclass(frozen=True, slots=True)
class Presence:
    client_id: int
    name: str
    color: str
    cursor_anchor: int | None
    cursor_head: int | None


def sanitize_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = CONTROL_CHARACTERS.sub("", raw).strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return None
    return cleaned[:MAX_NAME_LENGTH]


def palette_color(client_id: int) -> str:
    return PALETTE[client_id % len(PALETTE)]


def _cursor_offset(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > MAX_CURSOR_OFFSET:
        return None
    return value


def presence_from_state(client_id: int, state: Mapping[str, Any] | None) -> Presence | None:
    if not state:
        return None
    user = state.get("user")
    if not isinstance(user, Mapping):
        return None
    name = sanitize_name(user.get("name"))
    if name is None:
        return None
    color = user.get("color")
    if not isinstance(color, str) or not COLOR_PATTERN.match(color):
        color = palette_color(client_id)
    anchor: int | None = None
    head: int | None = None
    cursor = state.get("cursor")
    if isinstance(cursor, Mapping):
        anchor = _cursor_offset(cursor.get("anchor"))
        head = _cursor_offset(cursor.get("head"))
        if anchor is None or head is None:
            anchor = None
            head = None
    return Presence(
        client_id=client_id,
        name=name,
        color=color.lower(),
        cursor_anchor=anchor,
        cursor_head=head,
    )
