"""Pydantic request and response models for the HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from server.validation import normalize_label, normalize_title, validate_room_id


class RoomCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=160)
    room_id: str | None = Field(default=None, max_length=64)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        return normalize_title(value)

    @field_validator("room_id")
    @classmethod
    def _clean_room_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_room_id(value)


class RoomOut(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    latest_version: int
    snapshot_count: int
    update_count: int
    active_clients: int


class RoomListOut(BaseModel):
    items: list[RoomOut]
    total: int
    limit: int
    offset: int


class SnapshotOut(BaseModel):
    version: int
    update_count: int
    seq_high: int
    size_bytes: int
    label: str | None
    created_at: datetime


class SnapshotListOut(BaseModel):
    items: list[SnapshotOut]
    total: int
    limit: int
    offset: int
    latest_version: int


class SnapshotDetail(SnapshotOut):
    frames: int
    payload_b64: str


class RestoreOut(SnapshotDetail):
    restored_from: int


class CheckpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=120)

    @field_validator("label")
    @classmethod
    def _clean_label(cls, value: str | None) -> str | None:
        return normalize_label(value)


class CheckpointOut(BaseModel):
    created: bool
    snapshot: SnapshotOut


class HealthOut(BaseModel):
    status: str
    database: str
    version: str
    rooms: int
    snapshots: int
    updates: int
    bytes: int


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class ErrorOut(BaseModel):
    error: ErrorBody
