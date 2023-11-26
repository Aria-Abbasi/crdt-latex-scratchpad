"""WebSocket helpers that speak the relay protocol byte for byte."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from starlette.testclient import TestClient, WebSocketTestSession

from server.config import Settings
from server.protocol import (
    MESSAGE_AWARENESS,
    MESSAGE_CONTROL,
    MESSAGE_SYNC,
    AwarenessEntry,
    awareness_frame,
    control_frame,
    decode_awareness,
    decode_control,
    decode_frame,
    decode_sync,
    update_frame,
)

MAX_TEST_FRAME = 4 * 1024 * 1024


def build_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "DATABASE_URL": f"sqlite:///{tmp_path / 'scratchpad-test.db'}",
        "SNAPSHOT_DEBOUNCE_MS": "60000",
        "SNAPSHOT_MAX_DELAY_MS": "60000",
        "LOG_LEVEL": "WARNING",
    }
    values.update(overrides)
    return Settings.from_env({str(key): str(value) for key, value in values.items()})


def hello_frame(since: int = 0, protocol: int = 1) -> bytes:
    return control_frame({"type": "hello", "protocol": protocol, "since": since})


def room_url(room_id: str, token: str | None = None) -> str:
    url = f"/ws/rooms/{room_id}"
    if token is not None:
        url += f"?token={token}"
    return url


def connect(client: TestClient, room_id: str, token: str | None = None) -> WebSocketTestSession:
    return client.websocket_connect(room_url(room_id, token))


def read_frame(ws: WebSocketTestSession) -> tuple[int, bytes]:
    return decode_frame(ws.receive_bytes(), MAX_TEST_FRAME)


def read_control(ws: WebSocketTestSession) -> dict[str, Any]:
    kind, payload = read_frame(ws)
    assert kind == MESSAGE_CONTROL, f"expected a control frame, received type {kind}"
    return decode_control(payload)


def read_sync(ws: WebSocketTestSession) -> tuple[int, bytes]:
    kind, payload = read_frame(ws)
    assert kind == MESSAGE_SYNC, f"expected a sync frame, received type {kind}"
    return decode_sync(payload)


def read_awareness(ws: WebSocketTestSession) -> dict[int, AwarenessEntry]:
    kind, payload = read_frame(ws)
    assert kind == MESSAGE_AWARENESS, f"expected an awareness frame, received type {kind}"
    return decode_awareness(payload)


def handshake(ws: WebSocketTestSession, since: int = 0) -> dict[str, Any]:
    """Complete the hello handshake, discarding replayed binary frames."""

    ws.send_bytes(hello_frame(since))
    welcome: dict[str, Any] | None = None
    while True:
        kind, payload = read_frame(ws)
        if kind != MESSAGE_CONTROL:
            continue
        message = decode_control(payload)
        if message["type"] == "welcome":
            welcome = message
        elif message["type"] == "replay_done":
            assert welcome is not None, "replay_done arrived before welcome"
            return welcome


def send_update(ws: WebSocketTestSession, update: bytes) -> int:
    ws.send_bytes(update_frame(update))
    while True:
        message = read_control(ws)
        if message["type"] == "applied":
            return int(message["seq"])


def send_awareness(
    ws: WebSocketTestSession,
    client_id: int,
    clock: int,
    state: dict[str, Any] | None,
) -> None:
    ws.send_bytes(awareness_frame([AwarenessEntry(client_id, clock, state)]))


def expect_update(ws: WebSocketTestSession, expected: bytes) -> None:
    subtype, blob = read_sync(ws)
    assert subtype == 2, f"expected a live update frame, received sync subtype {subtype}"
    assert blob == expected


def expect_step2(ws: WebSocketTestSession, expected: bytes) -> None:
    subtype, blob = read_sync(ws)
    assert subtype == 1, f"expected a replayed step2 frame, received sync subtype {subtype}"
    assert blob == expected
