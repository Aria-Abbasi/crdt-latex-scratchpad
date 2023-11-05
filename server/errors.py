"""Typed errors shared by the HTTP API and the WebSocket relay."""

from __future__ import annotations


class ScratchpadError(Exception):
    """Base class for every expected failure in the relay."""

    code = "internal_error"
    status_code = 500

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ConfigurationError(ScratchpadError):
    code = "configuration_error"
    status_code = 500


class ProtocolError(ScratchpadError):
    code = "protocol_error"
    status_code = 400


class FrameTooLarge(ProtocolError):
    code = "frame_too_large"
    status_code = 413


class Unauthorized(ScratchpadError):
    code = "unauthorized"
    status_code = 401


class RoomNotFound(ScratchpadError):
    code = "room_not_found"
    status_code = 404


class RoomExists(ScratchpadError):
    code = "room_exists"
    status_code = 409


class SnapshotNotFound(ScratchpadError):
    code = "snapshot_not_found"
    status_code = 404


class SnapshotTooLarge(ScratchpadError):
    code = "snapshot_too_large"
    status_code = 413


class RoomFull(ScratchpadError):
    code = "room_full"
    status_code = 429


class RateLimited(ScratchpadError):
    code = "rate_limited"
    status_code = 429


class InvalidRoomId(ScratchpadError, ValueError):
    code = "invalid_room_id"
    status_code = 400


class SequenceConflict(ScratchpadError):
    code = "sequence_conflict"
    status_code = 409


class DatabaseUnavailable(ScratchpadError):
    code = "database_unavailable"
    status_code = 503
