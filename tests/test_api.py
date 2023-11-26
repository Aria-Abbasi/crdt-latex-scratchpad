"""HTTP API tests: validation, structured errors, snapshots and CORS."""

from __future__ import annotations

import base64

from fastapi.testclient import TestClient

from server.protocol import decode_snapshot_payload


def test_health_reports_database_and_counts(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["rooms"] == 0
    assert "scratchpad-test.db" in body["database"]


def test_index_describes_the_service(client: TestClient) -> None:
    body = client.get("/").json()
    assert body["service"] == "crdt-latex-scratchpad"
    assert body["websocket"] == "/ws/rooms/{room_id}"


def test_create_room_with_generated_and_explicit_ids(client: TestClient) -> None:
    created = client.post("/api/rooms", json={"title": "Algebra Notes"})
    assert created.status_code == 201
    generated = created.json()
    assert generated["id"].startswith("algebra-notes-")
    assert generated["latest_version"] == 0

    explicit = client.post(
        "/api/rooms", json={"title": "Explicit", "room_id": "linear-algebra"}
    )
    assert explicit.status_code == 201
    assert explicit.json()["id"] == "linear-algebra"

    duplicate = client.post("/api/rooms", json={"title": "Dup", "room_id": "linear-algebra"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "room_exists"


def test_create_room_validation_errors(client: TestClient) -> None:
    empty = client.post("/api/rooms", json={"title": "   "})
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "validation_error"
    assert empty.json()["error"]["details"]

    traversal = client.post("/api/rooms", json={"title": "Bad", "room_id": "../escape"})
    assert traversal.status_code == 422
    assert "room id" in traversal.json()["error"]["details"][0]["message"]

    unknown_field = client.post("/api/rooms", json={"title": "X", "color": "red"})
    assert unknown_field.status_code == 422


def test_get_room_and_missing_room(client: TestClient, room: str) -> None:
    body = client.get(f"/api/rooms/{room}").json()
    assert body["title"] == "Test Room"
    assert body["active_clients"] == 0
    missing = client.get("/api/rooms/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "room_not_found"
    invalid = client.get("/api/rooms/bad..id")
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "invalid_room_id"


def test_list_rooms_pagination(client: TestClient) -> None:
    for index in range(3):
        client.post("/api/rooms", json={"title": f"Room {index}", "room_id": f"room-{index}"})
    page = client.get("/api/rooms", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 3
    assert page["limit"] == 2 and page["offset"] == 1
    assert len(page["items"]) == 2
    bad = client.get("/api/rooms", params={"limit": 0})
    assert bad.status_code == 422


def test_checkpoint_of_an_empty_room_creates_an_empty_snapshot(client: TestClient, room: str) -> None:
    response = client.post(f"/api/rooms/{room}/snapshots", json={"label": "genesis"})
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is True
    snapshot = body["snapshot"]
    assert (snapshot["version"], snapshot["update_count"], snapshot["label"]) == (1, 0, "genesis")
    detail = client.get(f"/api/rooms/{room}/snapshots/1").json()
    assert detail["frames"] == 0
    assert decode_snapshot_payload(base64.b64decode(detail["payload_b64"])) == []


def test_checkpoint_is_idempotent_when_nothing_changed(client: TestClient, room: str) -> None:
    first = client.post(f"/api/rooms/{room}/snapshots", json={}).json()
    second = client.post(f"/api/rooms/{room}/snapshots", json={}).json()
    assert first["created"] is True
    assert second["created"] is False
    assert second["snapshot"]["version"] == first["snapshot"]["version"]


def test_checkpoint_unknown_room(client: TestClient) -> None:
    response = client.post("/api/rooms/ghost/snapshots", json={})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "room_not_found"


def test_snapshot_list_is_empty_for_a_new_room(client: TestClient, room: str) -> None:
    body = client.get(f"/api/rooms/{room}/snapshots").json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["latest_version"] == 0


def test_missing_snapshot_and_restore_return_structured_errors(client: TestClient, room: str) -> None:
    missing = client.get(f"/api/rooms/{room}/snapshots/4")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "snapshot_not_found"
    restore = client.post(f"/api/rooms/{room}/snapshots/4/restore")
    assert restore.status_code == 404
    assert restore.json()["error"]["code"] == "snapshot_not_found"


def test_checkpoint_label_validation(client: TestClient, room: str) -> None:
    too_long = client.post(f"/api/rooms/{room}/snapshots", json={"label": "x" * 200})
    assert too_long.status_code == 422
    unknown = client.post(f"/api/rooms/{room}/snapshots", json={"other": 1})
    assert unknown.status_code == 422


def test_cors_preflight_allows_the_configured_origin(client: TestClient) -> None:
    response = client.options(
        "/api/rooms",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
