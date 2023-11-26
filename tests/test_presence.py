"""Presence parsing must treat awareness payloads as untrusted input."""

from __future__ import annotations

import pytest

from server.presence import (
    PALETTE,
    palette_color,
    presence_from_state,
    sanitize_name,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ada", "Ada"),
        ("  Ada   Lovelace  ", "Ada Lovelace"),
        ("Grace\x00Hopper", "GraceHopper"),
        ("\n\t", None),
        ("x" * 200, "x" * 64),
        (42, None),
        (None, None),
    ],
)
def test_sanitize_name(raw: object, expected: str | None) -> None:
    assert sanitize_name(raw) == expected


def test_valid_presence_state_is_parsed() -> None:
    state = {
        "user": {"name": "Ada", "color": "#ABCDEF"},
        "cursor": {"anchor": 3, "head": 9},
    }
    presence = presence_from_state(12, state)
    assert presence is not None
    assert presence.name == "Ada"
    assert presence.color == "#abcdef"
    assert (presence.cursor_anchor, presence.cursor_head) == (3, 9)


def test_invalid_colour_falls_back_to_the_palette() -> None:
    presence = presence_from_state(5, {"user": {"name": "Bo", "color": "red"}})
    assert presence is not None
    assert presence.color == PALETTE[5 % len(PALETTE)]
    assert palette_color(5) == presence.color


@pytest.mark.parametrize(
    "cursor",
    [
        {"anchor": -1, "head": 2},
        {"anchor": True, "head": 2},
        {"anchor": 1},
        {"anchor": "1", "head": 2},
        {"anchor": 1, "head": 10_000_001},
        "not-a-mapping",
    ],
)
def test_invalid_cursor_is_dropped_but_presence_survives(cursor: object) -> None:
    presence = presence_from_state(1, {"user": {"name": "Ada"}, "cursor": cursor})
    assert presence is not None
    assert presence.cursor_anchor is None
    assert presence.cursor_head is None


@pytest.mark.parametrize(
    "state",
    [None, {}, {"cursor": {"anchor": 1, "head": 1}}, {"user": "not-a-dict"},
     {"user": {"name": ""}}],
)
def test_states_without_a_valid_user_are_ignored(state: object) -> None:
    assert presence_from_state(1, state) is None  # type: ignore[arg-type]
