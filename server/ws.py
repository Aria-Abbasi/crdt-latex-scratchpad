"""WebSocket endpoint for a collaboration room."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Query, WebSocket
from starlette.websockets import WebSocketDisconnect

from server.config import Settings
from server.errors import FrameTooLarge, InvalidRoomId, ProtocolError, RateLimited, RoomFull
from server.hub import ClientConnection, RoomHub
from server.logging_setup import get_logger
from server.protocol import control_frame
from server.validation import token_matches, validate_room_id

router = APIRouter()
logger = get_logger("ws")


async def _reject(websocket: WebSocket, code: str, message: str, close_code: int) -> None:
    with contextlib.suppress(Exception):
        await websocket.send_bytes(control_frame({"type": "error", "code": code, "message": message}))
    with contextlib.suppress(Exception):
        await websocket.close(code=close_code, reason=code)


@router.websocket("/ws/rooms/{room_id}")
async def room_socket(
    websocket: WebSocket,
    room_id: str,
    token: str | None = Query(default=None, max_length=256),
) -> None:
    settings: Settings = websocket.app.state.settings
    hub: RoomHub = websocket.app.state.hub
    presented = token or websocket.headers.get("x-room-token")
    connection: ClientConnection | None = None
    await websocket.accept()
    try:
        room_id = validate_room_id(room_id)
    except InvalidRoomId as exc:
        await _reject(websocket, exc.code, exc.message, 1008)
        return
    if not token_matches(settings.room_token, presented):
        await _reject(websocket, "unauthorized", "a valid room token is required", 1008)
        return
    try:
        connection = await hub.register(websocket, room_id)
    except RoomFull as exc:
        await _reject(websocket, exc.code, exc.message, 1013)
        return
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            data = message.get("bytes")
            if data is None:
                raise ProtocolError("text frames are not supported; send binary Yjs frames")
            await hub.handle_frame(connection, data)
    except WebSocketDisconnect:
        logger.debug("ws.client_disconnected", extra={"room": room_id})
    except (ProtocolError, RateLimited) as exc:
        close_code = 1009 if isinstance(exc, FrameTooLarge) else 1008
        await _reject(websocket, exc.code, exc.message, close_code)
    except RuntimeError:
        logger.info("ws.receive_closed", extra={"room": room_id})
    finally:
        if connection is not None:
            with contextlib.suppress(Exception):
                await hub.unregister(connection)
