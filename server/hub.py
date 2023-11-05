"""Room relay: membership, binary fan-out, awareness and snapshot flushing.

The relay is deliberately stateless with respect to the CRDT itself. It stores
the ordered stream of Yjs updates, assigns sequence numbers, and replays the
stream on reconnect. It never rewrites updates, which is what makes concurrent
edits merge correctly: every client eventually applies the same set of
commutative updates and Yjs resolves the interleaving.

Snapshotting strategy:

* every accepted update is appended to the durable log immediately;
* a quiet-period timer (debounced, with a maximum-age cap for non-stop editors)
  folds the log into a new snapshot version;
* snapshots store the ordered update list through seq N, the raw log entries they
  cover are deleted, and SNAPSHOT_RETENTION bounds the number of versions. Stored
  bytes therefore track editing history, not document size, until a Yjs-aware
  compactor is added.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Sequence
from typing import Any

from starlette.websockets import WebSocket

from server.config import Settings
from server.errors import ProtocolError, RateLimited, RoomFull, SnapshotTooLarge
from server.limits import TokenBucket
from server.logging_setup import get_logger
from server.presence import Presence, presence_from_state
from server.protocol import (
    MAX_AWARENESS_CLIENTS,
    MAX_SAFE_INTEGER,
    MESSAGE_AWARENESS,
    MESSAGE_CONTROL,
    MESSAGE_SYNC,
    SYNC_STEP1,
    SYNC_STEP2,
    SYNC_UPDATE,
    AwarenessEntry,
    awareness_frame,
    control_frame,
    decode_awareness,
    decode_control,
    decode_frame,
    decode_snapshot_payload,
    decode_state_vector,
    decode_sync,
    encode_snapshot_payload,
    step2_frame,
    update_frame,
)
from server.repository import Repository, SnapshotRecord
from server.validation import title_from_room_id

PROTOCOL_VERSION = 1
REPLAY_BATCH = 500
FLUSH_BATCH = 1000


class FlushResult:
    __slots__ = ("snapshot", "created")

    def __init__(self, snapshot: SnapshotRecord | None, created: bool) -> None:
        self.snapshot = snapshot
        self.created = created


class ClientConnection:
    """One WebSocket subscriber with its own outbound lock and rate limiter."""

    __slots__ = (
        "websocket",
        "room_id",
        "client_ref",
        "send_lock",
        "bucket",
        "awareness",
        "hello_received",
        "closed",
        "connected_at",
    )

    def __init__(self, websocket: WebSocket, room_id: str, frames_per_second: int) -> None:
        self.websocket = websocket
        self.room_id = room_id
        self.client_ref = f"c{secrets.token_hex(4)}"
        self.send_lock = asyncio.Lock()
        self.bucket = TokenBucket(
            rate=float(frames_per_second),
            capacity=float(max(20, frames_per_second)),
        )
        self.awareness: dict[int, AwarenessEntry] = {}
        self.hello_received = False
        self.closed = False
        self.connected_at = time.monotonic()

    async def send(self, frame: bytes) -> None:
        async with self.send_lock:
            await self.websocket.send_bytes(frame)


class RoomState:
    __slots__ = (
        "room_id",
        "clients",
        "lock",
        "seq",
        "seq_loaded",
        "awareness_states",
        "awareness_clocks",
        "awareness_owner",
        "flush_task",
        "dirty_since",
    )

    def __init__(self, room_id: str) -> None:
        self.room_id = room_id
        self.clients: set[ClientConnection] = set()
        self.lock = asyncio.Lock()
        self.seq = 0
        self.seq_loaded = False
        self.awareness_states: dict[int, dict[str, Any]] = {}
        self.awareness_clocks: dict[int, int] = {}
        self.awareness_owner: dict[int, ClientConnection] = {}
        self.flush_task: asyncio.Task[None] | None = None
        self.dirty_since: float | None = None


class RoomHub:
    def __init__(self, repository: Repository, settings: Settings) -> None:
        self._repo = repository
        self._settings = settings
        self._rooms: dict[str, RoomState] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._shutdown = False
        self._logger = get_logger("hub")

    # ------------------------------------------------------------------ rooms
    def _state(self, room_id: str) -> RoomState:
        state = self._rooms.get(room_id)
        if state is None:
            state = RoomState(room_id)
            self._rooms[room_id] = state
        return state

    def active_clients(self, room_id: str) -> int:
        state = self._rooms.get(room_id)
        return len(state.clients) if state is not None else 0

    def presence_for(self, room_id: str) -> list[Presence]:
        state = self._rooms.get(room_id)
        if state is None:
            return []
        peers: list[Presence] = []
        for client_id, raw in state.awareness_states.items():
            owner = state.awareness_owner.get(client_id)
            if owner is None or owner.closed:
                continue
            peer = presence_from_state(client_id, raw)
            if peer is not None:
                peers.append(peer)
        peers.sort(key=lambda peer: (peer.name.lower(), peer.client_id))
        return peers

    async def register(self, websocket: WebSocket, room_id: str) -> ClientConnection:
        state = self._state(room_id)
        async with state.lock:
            if len(state.clients) >= self._settings.max_room_clients:
                raise RoomFull(f"room {room_id!r} already has {len(state.clients)} clients")
            await self._repo.ensure_room(room_id, title_from_room_id(room_id))
            if not state.seq_loaded:
                state.seq = await self._repo.max_seq(room_id)
                state.seq_loaded = True
            connection = ClientConnection(
                websocket, room_id, frames_per_second=self._settings.max_frames_per_second
            )
            state.clients.add(connection)
        self._logger.info(
            "ws.connected",
            extra={
                "room": room_id,
                "client": connection.client_ref,
                "clients": len(state.clients),
                "seq": state.seq,
            },
        )
        return connection

    async def unregister(self, connection: ClientConnection) -> None:
        connection.closed = True
        state = self._rooms.get(connection.room_id)
        if state is None:
            return
        state.clients.discard(connection)
        removal_frames: list[bytes] = []
        for client_id in [cid for cid, owner in state.awareness_owner.items() if owner is connection]:
            clock = state.awareness_clocks.get(client_id, 0) + 1
            state.awareness_owner.pop(client_id, None)
            state.awareness_states.pop(client_id, None)
            state.awareness_clocks[client_id] = clock
            connection.awareness.pop(client_id, None)
            removal_frames.append(awareness_frame([AwarenessEntry(client_id, clock, None)]))
        if removal_frames:
            await self.broadcast(connection.room_id, removal_frames)
        if state.dirty_since is not None:
            self._schedule_flush(state)
        self._logger.info(
            "ws.disconnected",
            extra={
                "room": connection.room_id,
                "client": connection.client_ref,
                "clients": len(state.clients),
            },
        )

    # --------------------------------------------------------------- delivery
    async def deliver(self, connection: ClientConnection, frames: Sequence[bytes]) -> bool:
        for frame in frames:
            if connection.closed:
                return False
            try:
                await connection.send(frame)
            except Exception:
                connection.closed = True
                self._logger.warning(
                    "ws.send_failed",
                    extra={"room": connection.room_id, "client": connection.client_ref},
                )
                return False
        return True

    async def broadcast(
        self,
        room_id: str,
        frames: Sequence[bytes],
        *,
        exclude: ClientConnection | None = None,
    ) -> int:
        state = self._rooms.get(room_id)
        if state is None or not frames:
            return 0
        delivered = 0
        for client in list(state.clients):
            if client is exclude or client.closed:
                continue
            if await self.deliver(client, frames):
                delivered += 1
        return delivered

    # ----------------------------------------------------------------- frames
    async def handle_frame(self, connection: ClientConnection, data: bytes) -> None:
        if connection.closed:
            return
        if not connection.bucket.take():
            raise RateLimited("inbound frame rate limit exceeded")
        message_type, payload = decode_frame(data, self._settings.max_frame_bytes)
        if message_type == MESSAGE_SYNC:
            await self._on_sync(connection, payload)
        elif message_type == MESSAGE_AWARENESS:
            await self._on_awareness(connection, payload)
        elif message_type == MESSAGE_CONTROL:
            await self._on_control(connection, payload)
        else:
            raise ProtocolError(f"unsupported message type {message_type}")

    async def _on_control(self, connection: ClientConnection, payload: bytes) -> None:
        data = decode_control(payload)
        kind = data.get("type")
        if kind == "hello":
            await self._on_hello(connection, data)
            return
        raise ProtocolError(f"unsupported control message {kind!r}")

    async def _on_hello(self, connection: ClientConnection, data: dict[str, Any]) -> None:
        if connection.hello_received:
            raise ProtocolError("hello may only be sent once per connection")
        protocol = data.get("protocol")
        if protocol is not None and protocol != PROTOCOL_VERSION:
            raise ProtocolError(f"unsupported protocol version {protocol!r}")
        since = data.get("since", 0)
        if isinstance(since, bool) or not isinstance(since, int):
            raise ProtocolError("hello.since must be an integer")
        if since < 0 or since > MAX_SAFE_INTEGER:
            raise ProtocolError("hello.since is out of range")
        connection.hello_received = True
        state = self._state(connection.room_id)
        async with state.lock:
            latest = await self._repo.latest_snapshot(connection.room_id)
            seq = state.seq
            clients = len(state.clients)
            reset = since > seq
            if reset:
                replay, count = [], 0
            else:
                replay, count = await self._replay_frames(connection.room_id, since)
        frames = [
            control_frame(
                {
                    "type": "welcome",
                    "protocol": PROTOCOL_VERSION,
                    "room": connection.room_id,
                    "seq": seq,
                    "snapshot_version": latest.version if latest is not None else 0,
                    "clients": clients,
                    "reset": reset,
                    "limits": {
                        "max_frame_bytes": self._settings.max_frame_bytes,
                        "max_frames_per_second": self._settings.max_frames_per_second,
                    },
                }
            )
        ]
        if reset:
            frames.append(control_frame({"type": "need_state"}))
            frames.append(
                control_frame({"type": "replay_done", "seq": seq, "count": 0, "reset": True})
            )
        else:
            frames.extend(replay)
            frames.append(
                control_frame(
                    {"type": "replay_done", "seq": seq, "count": count, "reset": False}
                )
            )
        awareness = self._awareness_snapshot(connection.room_id)
        if awareness is not None:
            frames.append(awareness)
        await self.deliver(connection, frames)
        self._logger.info(
            "ws.hello",
            extra={
                "room": connection.room_id,
                "client": connection.client_ref,
                "since": since,
                "seq": seq,
                "reset": reset,
            },
        )

    async def _replay_frames(self, room_id: str, since: int) -> tuple[list[bytes], int]:
        frames: list[bytes] = []
        start = since
        latest = await self._repo.latest_snapshot(room_id)
        if latest is not None and since < latest.seq_high:
            for update in decode_snapshot_payload(latest.payload):
                frames.append(step2_frame(update))
            start = latest.seq_high
        cursor = start
        while True:
            batch = await self._repo.updates_since(room_id, cursor, REPLAY_BATCH)
            if not batch:
                break
            for row in batch:
                frames.append(step2_frame(row.payload))
                cursor = row.seq
        return frames, len(frames)

    def _awareness_snapshot(self, room_id: str) -> bytes | None:
        state = self._rooms.get(room_id)
        if state is None or not state.awareness_states:
            return None
        entries = [
            AwarenessEntry(client_id, state.awareness_clocks.get(client_id, 0), raw)
            for client_id, raw in state.awareness_states.items()
        ]
        return awareness_frame(entries)

    async def _on_awareness(self, connection: ClientConnection, payload: bytes) -> None:
        entries = decode_awareness(payload)
        if not entries:
            return
        state = self._state(connection.room_id)
        newer: list[AwarenessEntry] = []
        for client_id, entry in entries.items():
            current = state.awareness_clocks.get(client_id, -1)
            if entry.clock <= current:
                continue
            owner = state.awareness_owner.get(client_id)
            if owner is not None and owner is not connection:
                continue
            owned = sum(1 for value in state.awareness_owner.values() if value is connection)
            if entry.state is not None and client_id not in state.awareness_states:
                if owned >= MAX_AWARENESS_CLIENTS // 8:
                    continue
                if len(state.awareness_states) >= MAX_AWARENESS_CLIENTS:
                    continue
            if len(state.awareness_clocks) > MAX_AWARENESS_CLIENTS * 2:
                for stale in [key for key in state.awareness_clocks if key not in state.awareness_states]:
                    state.awareness_clocks.pop(stale, None)
            state.awareness_clocks[client_id] = entry.clock
            if entry.state is None:
                state.awareness_states.pop(client_id, None)
                state.awareness_owner.pop(client_id, None)
                connection.awareness.pop(client_id, None)
            else:
                state.awareness_states[client_id] = entry.state
                state.awareness_owner[client_id] = connection
                connection.awareness[client_id] = entry
            newer.append(entry)
        if newer:
            await self.broadcast(
                connection.room_id,
                [awareness_frame(newer)],
                exclude=connection,
            )

    async def _on_sync(self, connection: ClientConnection, payload: bytes) -> None:
        subtype, blob = decode_sync(payload)
        if subtype == SYNC_STEP1:
            vector = decode_state_vector(blob)
            state = self._state(connection.room_id)
            async with state.lock:
                replay, count = await self._replay_frames(connection.room_id, 0)
            await self.deliver(
                connection,
                [
                    *replay,
                    control_frame(
                        {
                            "type": "resync_done",
                            "seq": state.seq,
                            "frames": count,
                            "clients": len(vector),
                        }
                    ),
                ],
            )
            return
        if subtype in (SYNC_STEP2, SYNC_UPDATE):
            await self._on_update(connection, blob)
            return
        raise ProtocolError(f"unsupported sync subtype {subtype}")

    async def _on_update(self, connection: ClientConnection, update: bytes) -> None:
        if not update:
            raise ProtocolError("empty Yjs update")
        state = self._state(connection.room_id)
        async with state.lock:
            seq = await self._repo.append_update(
                connection.room_id, update, client_id=connection.client_ref
            )
            state.seq = max(state.seq, seq)
            self._schedule_flush(state)
        await self.broadcast(connection.room_id, [update_frame(update)], exclude=connection)
        await self.broadcast(
            connection.room_id, [control_frame({"type": "seq", "seq": seq})], exclude=connection
        )
        await self.deliver(connection, [control_frame({"type": "applied", "seq": seq})])
        self._logger.info(
            "update.stored",
            extra={
                "room": connection.room_id,
                "client": connection.client_ref,
                "seq": seq,
                "bytes": len(update),
            },
        )

    # -------------------------------------------------------------- snapshots
    def _schedule_flush(self, state: RoomState) -> None:
        if self._shutdown:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        if state.dirty_since is None:
            state.dirty_since = now
        age = now - state.dirty_since
        delay = min(
            self._settings.debounce_seconds,
            max(0.0, self._settings.max_delay_seconds - age),
        )
        if state.flush_task is not None and not state.flush_task.done():
            state.flush_task.cancel()
        task = loop.create_task(self._delayed_flush(state.room_id, delay))
        state.flush_task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _delayed_flush(self, room_id: str, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self.flush_room(room_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._logger.exception("snapshot.flush_failed", extra={"room": room_id})

    async def flush_room(
        self, room_id: str, *, force: bool = False, label: str | None = None
    ) -> FlushResult:
        state = self._state(room_id)
        created_snapshot: SnapshotRecord | None = None
        async with state.lock:
            latest = await self._repo.latest_snapshot(room_id)
            start = latest.seq_high if latest is not None else 0
            rows = await self._repo.updates_since(room_id, start, FLUSH_BATCH)
            while len(rows) >= FLUSH_BATCH:
                more = await self._repo.updates_since(room_id, rows[-1].seq, FLUSH_BATCH)
                if not more:
                    break
                rows.extend(more)
            if not rows:
                state.dirty_since = None
                if force and latest is None:
                    empty = encode_snapshot_payload([])
                    created_snapshot = await self._repo.create_snapshot(
                        room_id,
                        empty,
                        update_count=0,
                        seq_high=state.seq,
                        label=label,
                    )
                    self._logger.info(
                        "snapshot.empty",
                        extra={"room": room_id, "version": created_snapshot.version},
                    )
                else:
                    return FlushResult(latest, False)
            else:
                base: list[bytes] = (
                    decode_snapshot_payload(latest.payload)
                    if latest is not None
                    else []
                )
                combined = [*base, *(row.payload for row in rows)]
                payload = encode_snapshot_payload(combined)
                if len(payload) > self._settings.max_snapshot_bytes:
                    raise SnapshotTooLarge(
                        f"snapshot of {len(payload)} bytes exceeds the "
                        f"{self._settings.max_snapshot_bytes} byte limit"
                    )
                high = rows[-1].seq
                created_snapshot = await self._repo.create_snapshot(
                    room_id,
                    payload,
                    update_count=len(combined),
                    seq_high=high,
                    label=label,
                )
                await self._repo.trim_updates(room_id, high)
                await self._repo.prune_snapshots(room_id, self._settings.snapshot_retention)
                state.seq = max(state.seq, high)
                state.dirty_since = None
                self._logger.info(
                    "snapshot.flushed",
                    extra={
                        "room": room_id,
                        "version": created_snapshot.version,
                        "seq_high": created_snapshot.seq_high,
                        "updates": created_snapshot.update_count,
                        "bytes": created_snapshot.size_bytes,
                    },
                )
        if created_snapshot is None:
            return FlushResult(latest, False)
        await self.broadcast(
            room_id,
            [
                control_frame(
                    {
                        "type": "snapshot",
                        "version": created_snapshot.version,
                        "seq_high": created_snapshot.seq_high,
                        "update_count": created_snapshot.update_count,
                        "size_bytes": created_snapshot.size_bytes,
                    }
                )
            ],
        )
        return FlushResult(created_snapshot, True)

    async def flush_all(self) -> int:
        flushed = 0
        for room_id in list(self._rooms):
            try:
                result = await self.flush_room(room_id)
            except Exception:
                self._logger.exception("snapshot.flush_failed", extra={"room": room_id})
                continue
            if result.created:
                flushed += 1
        return flushed

    async def shutdown(self) -> None:
        self._shutdown = True
        pending = [task for task in self._tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self.flush_all()
        self._logger.info("hub.shutdown", extra={"rooms": len(self._rooms)})
