"""HTTP API for rooms, checkpoints and version history."""

from __future__ import annotations

import base64

from fastapi import APIRouter, Path, Query, Request

from server import __version__
from server.db import ping
from server.errors import DatabaseUnavailable, SnapshotNotFound, SnapshotTooLarge
from server.hub import RoomHub
from server.logging_setup import get_logger
from server.protocol import decode_snapshot_payload
from server.repository import Repository, RoomSummary, SnapshotRecord
from server.schemas import (
    CheckpointOut,
    CheckpointRequest,
    HealthOut,
    RestoreOut,
    RoomCreate,
    RoomListOut,
    RoomOut,
    SnapshotDetail,
    SnapshotListOut,
    SnapshotOut,
)
from server.validation import slugify_title, validate_room_id

router = APIRouter()
logger = get_logger("api")


def _repository(request: Request) -> Repository:
    return request.app.state.repository


def _hub(request: Request) -> RoomHub:
    return request.app.state.hub


def _room_out(summary: RoomSummary, active_clients: int) -> RoomOut:
    return RoomOut(
        id=summary.room.id,
        title=summary.room.title,
        created_at=summary.room.created_at,
        updated_at=summary.room.updated_at,
        latest_version=summary.latest_version,
        snapshot_count=summary.snapshot_count,
        update_count=summary.update_count,
        active_clients=active_clients,
    )


def _snapshot_out(snapshot: SnapshotRecord) -> SnapshotOut:
    return SnapshotOut(
        version=snapshot.version,
        update_count=snapshot.update_count,
        seq_high=snapshot.seq_high,
        size_bytes=snapshot.size_bytes,
        label=snapshot.label,
        created_at=snapshot.created_at,
    )


def _snapshot_payload(snapshot: SnapshotRecord, max_bytes: int) -> tuple[int, str]:
    if len(snapshot.payload) > max_bytes:
        raise SnapshotTooLarge(
            f"snapshot of {len(snapshot.payload)} bytes exceeds the {max_bytes} byte response limit"
        )
    frames = len(decode_snapshot_payload(snapshot.payload))
    encoded = base64.b64encode(snapshot.payload).decode("ascii")
    return frames, encoded


@router.get("/healthz", response_model=HealthOut, tags=["ops"])
async def healthz(request: Request) -> HealthOut:
    healthy = await ping(request.app.state.engine)
    if not healthy:
        raise DatabaseUnavailable("database connection failed")
    stats = await _repository(request).stats()
    return HealthOut(
        status="ok",
        database=request.app.state.settings.database_display,
        version=__version__,
        rooms=stats.rooms,
        snapshots=stats.snapshots,
        updates=stats.updates,
        bytes=stats.bytes,
    )


@router.get("/api/rooms", response_model=RoomListOut, tags=["rooms"])
async def list_rooms(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> RoomListOut:
    repository = _repository(request)
    hub = _hub(request)
    summaries = await repository.list_rooms(limit=limit, offset=offset)
    total = await repository.count_rooms()
    return RoomListOut(
        items=[_room_out(summary, hub.active_clients(summary.room.id)) for summary in summaries],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/api/rooms", response_model=RoomOut, status_code=201, tags=["rooms"])
async def create_room(payload: RoomCreate, request: Request) -> RoomOut:
    repository = _repository(request)
    room_id = payload.room_id or slugify_title(payload.title)
    room = await repository.create_room(room_id, payload.title)
    logger.info("room.created", extra={"room": room.id})
    return RoomOut(
        id=room.id,
        title=room.title,
        created_at=room.created_at,
        updated_at=room.updated_at,
        latest_version=0,
        snapshot_count=0,
        update_count=0,
        active_clients=0,
    )


@router.get("/api/rooms/{room_id}", response_model=RoomOut, tags=["rooms"])
async def get_room(room_id: str, request: Request) -> RoomOut:
    validated = validate_room_id(room_id)
    summary = await _repository(request).room_summary(validated)
    return _room_out(summary, _hub(request).active_clients(validated))


@router.get(
    "/api/rooms/{room_id}/snapshots", response_model=SnapshotListOut, tags=["snapshots"]
)
async def list_snapshots(
    room_id: str,
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> SnapshotListOut:
    validated = validate_room_id(room_id)
    repository = _repository(request)
    snapshots, total = await repository.list_snapshots(validated, limit=limit, offset=offset)
    latest = await repository.latest_snapshot(validated)
    return SnapshotListOut(
        items=[_snapshot_out(snapshot) for snapshot in snapshots],
        total=total,
        limit=limit,
        offset=offset,
        latest_version=latest.version if latest is not None else 0,
    )


@router.get(
    "/api/rooms/{room_id}/snapshots/{version}",
    response_model=SnapshotDetail,
    tags=["snapshots"],
)
async def get_snapshot(
    room_id: str,
    request: Request,
    version: int = Path(ge=1, le=2**31 - 1),
) -> SnapshotDetail:
    validated = validate_room_id(room_id)
    settings = request.app.state.settings
    snapshot = await _repository(request).get_snapshot(validated, version)
    frames, encoded = _snapshot_payload(snapshot, settings.max_snapshot_bytes)
    return SnapshotDetail(
        **_snapshot_out(snapshot).model_dump(),
        frames=frames,
        payload_b64=encoded,
    )


@router.post(
    "/api/rooms/{room_id}/snapshots",
    response_model=CheckpointOut,
    tags=["snapshots"],
)
async def checkpoint(
    room_id: str, payload: CheckpointRequest, request: Request
) -> CheckpointOut:
    validated = validate_room_id(room_id)
    repository = _repository(request)
    await repository.get_room(validated)
    result = await _hub(request).flush_room(validated, force=True, label=payload.label)
    if result.snapshot is None:
        raise SnapshotNotFound(f"room {validated!r} has no snapshot to return")
    return CheckpointOut(
        created=result.created,
        snapshot=_snapshot_out(result.snapshot),
    )


@router.post(
    "/api/rooms/{room_id}/snapshots/{version}/restore",
    response_model=RestoreOut,
    tags=["snapshots"],
)
async def restore_snapshot(
    room_id: str,
    request: Request,
    version: int = Path(ge=1, le=2**31 - 1),
) -> RestoreOut:
    validated = validate_room_id(room_id)
    repository = _repository(request)
    settings = request.app.state.settings
    snapshot = await repository.get_snapshot(validated, version)
    frames, encoded = _snapshot_payload(snapshot, settings.max_snapshot_bytes)
    label = f"restored from v{version}"
    await repository.set_pending_label(validated, label)
    logger.info(
        "snapshot.restore_requested",
        extra={"room": validated, "version": version, "label": label},
    )
    return RestoreOut(
        **_snapshot_out(snapshot).model_dump(),
        frames=frames,
        payload_b64=encoded,
        restored_from=version,
    )
