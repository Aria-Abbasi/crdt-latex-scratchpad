"""WebSocket relay tests: broadcast, presence, replay, limits and persistence."""

from __future__ import annotations

import base64
import time

import pytest
from fastapi.testclient import TestClient
from helpers import (
    build_settings,
    connect,
    expect_step2,
    expect_update,
    handshake,
    hello_frame,
    read_awareness,
    read_control,
    read_frame,
    read_sync,
    send_awareness,
    send_update,
)
from starlette.websockets import WebSocketDisconnect

from server.main import create_app
from server.protocol import (
    MESSAGE_CONTROL,
    decode_control,
    decode_snapshot_payload,
    encode_state_vector,
    step1_frame,
    update_frame,
)


def _drain_to_error(ws, limit: int = 200) -> dict[str, object] | None:
    for _ in range(limit):
        try:
            kind, payload = read_frame(ws)
        except WebSocketDisconnect:
            return None
        if kind == MESSAGE_CONTROL:
            message = decode_control(payload)
            if message["type"] == "error":
                return message
    raise AssertionError("relay never reported an error")


def _expect_close(ws) -> None:
    with pytest.raises(WebSocketDisconnect):
        ws.receive_bytes()


def test_hello_returns_welcome_and_replay_marker(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        ws.send_bytes(hello_frame())
        welcome = read_control(ws)
        assert welcome["type"] == "welcome"
        assert welcome["protocol"] == 1
        assert welcome["room"] == room
        assert welcome["seq"] == 0
        assert welcome["snapshot_version"] == 0
        assert welcome["clients"] == 1
        assert welcome["reset"] is False
        assert welcome["limits"]["max_frame_bytes"] > 0
        assert welcome["limits"]["max_frames_per_second"] > 0
        done = read_control(ws)
        assert done == {"type": "replay_done", "seq": 0, "count": 0, "reset": False}


def test_hello_is_only_accepted_once(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        ws.send_bytes(hello_frame())
        error = read_control(ws)
        assert error["code"] == "protocol_error"
        _expect_close(ws)


def test_update_broadcast_and_sequence_numbers(client: TestClient, room: str) -> None:
    with connect(client, room) as alice, connect(client, room) as bob:
        handshake(alice)
        handshake(bob)
        assert send_update(alice, b"update-one") == 1
        expect_update(bob, b"update-one")
        seq_notice = read_control(bob)
        assert seq_notice == {"type": "seq", "seq": 1}

        assert send_update(bob, b"update-two") == 2
        expect_update(alice, b"update-two")
        assert read_control(alice) == {"type": "seq", "seq": 2}


def test_rooms_are_isolated(client: TestClient, room: str) -> None:
    other = client.post("/api/rooms", json={"title": "Other"}).json()["id"]
    with connect(client, room) as first, connect(client, other) as second:
        handshake(first)
        handshake(second)
        send_update(first, b"only-in-first")
        second.send_bytes(step1_frame(encode_state_vector({})))
        while True:
            kind, payload = read_frame(second)
            if kind == MESSAGE_CONTROL:
                message = decode_control(payload)
                if message["type"] == "resync_done":
                    assert message["frames"] == 0
                    break
            else:
                pytest.fail(f"room isolation violated by frame type {kind}")


def test_replay_resumes_from_client_sequence(client: TestClient, room: str) -> None:
    with connect(client, room) as writer:
        handshake(writer)
        assert send_update(writer, b"one") == 1
        assert send_update(writer, b"two") == 2
    with connect(client, room) as reader:
        reader.send_bytes(hello_frame(since=1))
        welcome = read_control(reader)
        assert welcome["seq"] == 2
        expect_step2(reader, b"two")
        done = read_control(reader)
        assert done["type"] == "replay_done" and done["count"] == 1


def test_replay_reconstructs_the_whole_log(client: TestClient, room: str) -> None:
    with connect(client, room) as writer:
        handshake(writer)
        send_update(writer, b"first")
        send_update(writer, b"second")
    with connect(client, room) as reader:
        reader.send_bytes(hello_frame(since=0))
        read_control(reader)
        expect_step2(reader, b"first")
        expect_step2(reader, b"second")
        done = read_control(reader)
        assert done["count"] == 2


def test_client_ahead_of_the_relay_is_asked_for_its_state(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        ws.send_bytes(hello_frame(since=7))
        welcome = read_control(ws)
        assert welcome["reset"] is True
        assert welcome["seq"] == 0
        assert read_control(ws)["type"] == "need_state"
        done = read_control(ws)
        assert done["type"] == "replay_done" and done["reset"] is True
        assert send_update(ws, b"full-document-state") == 1


def test_awareness_presence_and_removal(client: TestClient, room: str) -> None:
    with connect(client, room) as bob:
        handshake(bob)
        with connect(client, room) as alice:
            handshake(alice)
            send_awareness(
                alice,
                11,
                1,
                {"user": {"name": "Ada", "color": "#2563eb"}, "cursor": {"anchor": 2, "head": 4}},
            )
            entries = read_awareness(bob)
            assert entries[11].clock == 1
            assert entries[11].state is not None
            assert entries[11].state["user"]["name"] == "Ada"

            peers = client.app.state.hub.presence_for(room)
            assert [(peer.name, peer.color, peer.cursor_head) for peer in peers] == [
                ("Ada", "#2563eb", 4)
            ]
        removal = read_awareness(bob)
        assert removal[11].state is None
        assert removal[11].clock == 2
        assert client.app.state.hub.presence_for(room) == []


def test_late_joiner_receives_an_awareness_snapshot(client: TestClient, room: str) -> None:
    with connect(client, room) as alice:
        handshake(alice)
        send_awareness(alice, 21, 2, {"user": {"name": "Grace", "color": "#16a34a"}})
        with connect(client, room) as bob:
            bob.send_bytes(hello_frame())
            while True:
                message = read_control(bob)
                if message["type"] == "replay_done":
                    break
            entries = read_awareness(bob)
            assert entries[21].state is not None
            assert entries[21].state["user"]["name"] == "Grace"


def test_stale_awareness_clocks_are_ignored(client: TestClient, room: str) -> None:
    with connect(client, room) as bob, connect(client, room) as alice:
        handshake(bob)
        handshake(alice)
        send_awareness(alice, 31, 5, {"user": {"name": "Newest"}})
        assert read_awareness(bob)[31].clock == 5
        send_awareness(alice, 31, 4, {"user": {"name": "Stale"}})
        send_awareness(alice, 31, 6, {"user": {"name": "Newer"}})
        entries = read_awareness(bob)
        assert entries[31].clock == 6
        assert entries[31].state is not None
        assert entries[31].state["user"]["name"] == "Newer"
        assert [peer.name for peer in client.app.state.hub.presence_for(room)] == ["Newer"]


def test_checkpoint_persists_a_compacted_snapshot(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        assert send_update(ws, b"u-one") == 1
        assert send_update(ws, b"u-two") == 2
    response = client.post(f"/api/rooms/{room}/snapshots", json={"label": "first draft"})
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is True
    snapshot = body["snapshot"]
    assert (snapshot["version"], snapshot["seq_high"], snapshot["update_count"]) == (1, 2, 2)
    assert snapshot["label"] == "first draft"

    detail = client.get(f"/api/rooms/{room}/snapshots/1").json()
    payload = base64.b64decode(detail["payload_b64"])
    assert decode_snapshot_payload(payload) == [b"u-one", b"u-two"]
    assert detail["frames"] == 2

    state = client.get(f"/api/rooms/{room}").json()
    assert state["latest_version"] == 1
    assert state["update_count"] == 0
    assert state["snapshot_count"] == 1


def test_snapshot_notification_is_broadcast(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        send_update(ws, b"notify-me")
        created = client.post(f"/api/rooms/{room}/snapshots", json={}).json()
        notice = read_control(ws)
        assert notice["type"] == "snapshot"
        assert notice["version"] == created["snapshot"]["version"]
        assert notice["update_count"] == 1


def test_snapshots_accumulate_across_checkpoints(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        send_update(ws, b"u1")
        send_update(ws, b"u2")
    client.post(f"/api/rooms/{room}/snapshots", json={})
    with connect(client, room) as ws:
        handshake(ws)
        assert send_update(ws, b"u3") == 3
    client.post(f"/api/rooms/{room}/snapshots", json={})
    detail = client.get(f"/api/rooms/{room}/snapshots/2").json()
    assert detail["frames"] == 3
    assert decode_snapshot_payload(base64.b64decode(detail["payload_b64"])) == [
        b"u1",
        b"u2",
        b"u3",
    ]


def test_snapshot_retention_prunes_older_versions(tmp_path) -> None:
    settings = build_settings(tmp_path, SNAPSHOT_RETENTION="2")
    with TestClient(create_app(settings)) as client:
        room = client.post("/api/rooms", json={"title": "Retained"}).json()["id"]
        for index in range(3):
            with connect(client, room) as ws:
                handshake(ws)
                send_update(ws, f"u{index}".encode())
            assert client.post(f"/api/rooms/{room}/snapshots", json={}).status_code == 200
        items = client.get(f"/api/rooms/{room}/snapshots").json()["items"]
        assert [item["version"] for item in items] == [3, 2]
        assert client.get(f"/api/rooms/{room}/snapshots/1").status_code == 404


def test_debounced_snapshot_is_written_automatically(tmp_path) -> None:
    settings = build_settings(
        tmp_path, SNAPSHOT_DEBOUNCE_MS="120", SNAPSHOT_MAX_DELAY_MS="800"
    )
    with TestClient(create_app(settings)) as client:
        room = client.post("/api/rooms", json={"title": "Debounced"}).json()["id"]
        with connect(client, room) as ws:
            handshake(ws)
            send_update(ws, b"debounced-update")
            deadline = time.monotonic() + 5.0
            state = client.get(f"/api/rooms/{room}").json()
            while state["latest_version"] < 1 and time.monotonic() < deadline:
                time.sleep(0.05)
                state = client.get(f"/api/rooms/{room}").json()
            assert state["latest_version"] == 1
            assert state["update_count"] == 0
            detail = client.get(f"/api/rooms/{room}/snapshots/1").json()
            assert decode_snapshot_payload(base64.b64decode(detail["payload_b64"])) == [
                b"debounced-update"
            ]


def test_snapshot_payload_survives_restart(tmp_path) -> None:
    settings = build_settings(tmp_path)
    with TestClient(create_app(settings)) as first:
        room = first.post("/api/rooms", json={"title": "Persistent"}).json()["id"]
        with connect(first, room) as ws:
            handshake(ws)
            send_update(ws, b"persisted-update")
        first.post(f"/api/rooms/{room}/snapshots", json={})
        payload_b64 = first.get(f"/api/rooms/{room}/snapshots/1").json()["payload_b64"]
    with TestClient(create_app(settings)) as second:
        detail = second.get(f"/api/rooms/{room}/snapshots/1")
        assert detail.status_code == 200
        assert detail.json()["payload_b64"] == payload_b64
        assert decode_snapshot_payload(base64.b64decode(payload_b64)) == [b"persisted-update"]


def test_restore_marks_the_next_snapshot(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        send_update(ws, b"v1-update")
    client.post(f"/api/rooms/{room}/snapshots", json={})
    with connect(client, room) as ws:
        handshake(ws)
        send_update(ws, b"v2-update")
    client.post(f"/api/rooms/{room}/snapshots", json={})

    restored = client.post(f"/api/rooms/{room}/snapshots/1/restore")
    assert restored.status_code == 200
    body = restored.json()
    assert body["restored_from"] == 1
    assert body["frames"] == 1
    assert decode_snapshot_payload(base64.b64decode(body["payload_b64"])) == [b"v1-update"]

    with connect(client, room) as ws:
        handshake(ws)
        assert send_update(ws, b"restored-edit") == 3
    client.post(f"/api/rooms/{room}/snapshots", json={})
    latest = client.get(f"/api/rooms/{room}/snapshots").json()["items"][0]
    assert latest["version"] == 3
    assert latest["label"] == "restored from v1"
    detail = client.get(f"/api/rooms/{room}/snapshots/3").json()
    assert decode_snapshot_payload(base64.b64decode(detail["payload_b64"])) == [
        b"v1-update",
        b"v2-update",
        b"restored-edit",
    ]


def test_room_token_is_enforced(tmp_path) -> None:
    settings = build_settings(tmp_path, ROOM_TOKEN="super-secret-token")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/rooms").status_code == 401
        created = client.post(
            "/api/rooms",
            json={"title": "Private"},
            headers={"X-Room-Token": "super-secret-token"},
        )
        assert created.status_code == 201
        room = created.json()["id"]
        assert client.get("/api/rooms?token=super-secret-token").status_code == 200
        with connect(client, room) as anonymous:
            error = read_control(anonymous)
            assert error["code"] == "unauthorized"
            _expect_close(anonymous)
        with connect(client, room, token="super-secret-token") as trusted:
            assert handshake(trusted)["room"] == room
        with connect(client, room, token="wrong-token-value") as wrong:
            assert read_control(wrong)["code"] == "unauthorized"
            _expect_close(wrong)


def test_token_cors_preflight_succeeds(tmp_path) -> None:
    settings = build_settings(tmp_path, ROOM_TOKEN="super-secret-token")
    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/api/rooms",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-room-token",
            },
        )
        assert response.status_code in {200, 204}
        assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_room_capacity_is_enforced(tmp_path) -> None:
    settings = build_settings(tmp_path, MAX_ROOM_CLIENTS="1")
    with TestClient(create_app(settings)) as client:
        room = client.post("/api/rooms", json={"title": "Tiny"}).json()["id"]
        with connect(client, room) as first:
            handshake(first)
            with connect(client, room) as second:
                error = read_control(second)
                assert error["code"] == "room_full"
                _expect_close(second)


def test_unknown_room_is_created_on_connect(client: TestClient) -> None:
    with connect(client, "fresh-room") as ws:
        assert handshake(ws)["room"] == "fresh-room"
    response = client.get("/api/rooms/fresh-room")
    assert response.status_code == 200
    assert response.json()["title"] == "Fresh Room"


def test_malformed_frame_closes_the_connection(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        ws.send_bytes(b"\x09")
        error = read_control(ws)
        assert error["code"] == "protocol_error"
        _expect_close(ws)


def test_invalid_awareness_payload_is_rejected(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        ws.send_bytes(b"\x01\x01\x01\x01\x01{")
        error = read_control(ws)
        assert error["code"] == "protocol_error"
        _expect_close(ws)


def test_text_frames_are_rejected(client: TestClient, room: str) -> None:
    with connect(client, room) as ws:
        handshake(ws)
        ws.send_text("hello")
        assert read_control(ws)["code"] == "protocol_error"
        _expect_close(ws)


def test_oversized_frames_are_rejected(tmp_path) -> None:
    settings = build_settings(tmp_path, MAX_FRAME_BYTES="1024")
    with TestClient(create_app(settings)) as client:
        room = client.post("/api/rooms", json={"title": "Small"}).json()["id"]
        with connect(client, room) as ws:
            handshake(ws)
            ws.send_bytes(update_frame(b"x" * 2048))
            assert read_control(ws)["code"] == "frame_too_large"
            _expect_close(ws)


def test_frame_rate_limit_closes_the_connection(tmp_path) -> None:
    settings = build_settings(tmp_path, MAX_FRAMES_PER_SECOND="1")
    with TestClient(create_app(settings)) as client:
        room = client.post("/api/rooms", json={"title": "Rate limited"}).json()["id"]
        with connect(client, room) as ws:
            handshake(ws)
            for _ in range(25):
                ws.send_bytes(step1_frame(encode_state_vector({})))
            error = _drain_to_error(ws)
            assert error is not None
            assert error["code"] == "rate_limited"
            _expect_close(ws)


def test_two_clients_converge_on_the_same_update_stream(client: TestClient, room: str) -> None:
    with connect(client, room) as alice, connect(client, room) as bob:
        handshake(alice)
        handshake(bob)
        first = send_update(alice, b"alice-edit")
        expect_update(bob, b"alice-edit")
        assert read_control(bob) == {"type": "seq", "seq": 1}
        second = send_update(bob, b"bob-edit")
        assert {first, second} == {1, 2}
        expect_update(alice, b"bob-edit")
        assert read_control(alice) == {"type": "seq", "seq": 2}
    client.post(f"/api/rooms/{room}/snapshots", json={})
    detail = client.get(f"/api/rooms/{room}/snapshots/1").json()
    updates = decode_snapshot_payload(base64.b64decode(detail["payload_b64"]))
    assert sorted(updates) == [b"alice-edit", b"bob-edit"]

    with connect(client, room) as late:
        late.send_bytes(hello_frame(since=0))
        read_control(late)
        replayed = [read_sync(late)[1] for _ in range(2)]
        assert replayed == [b"alice-edit", b"bob-edit"]
