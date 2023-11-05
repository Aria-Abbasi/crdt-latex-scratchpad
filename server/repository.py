"""Durable storage for rooms, the update log and compacted snapshots.

Every public method is async and delegates the blocking SQLAlchemy work to a
worker thread. All methods own their session and return immutable records, so
callers never touch a detached ORM instance.

On SQLite a process-wide write lock serialises writers: SQLite permits a single
writer, and serialising in-process is cheaper and more predictable than
retrying on SQLITE_BUSY. Readers run concurrently under WAL.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from server.errors import (
    RoomExists,
    RoomNotFound,
    SequenceConflict,
    SnapshotNotFound,
    SnapshotTooLarge,
)
from server.models import Room, Snapshot, Update, utc_now
from server.protocol import MAX_SAFE_INTEGER

DEFAULT_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024


class _NullLock:
    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        return False


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RoomRecord:
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    pending_label: str | None


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    room_id: str
    version: int
    payload: bytes
    update_count: int
    seq_high: int
    size_bytes: int
    label: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class UpdateRecord:
    seq: int
    payload: bytes
    client_id: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RoomSummary:
    room: RoomRecord
    latest_version: int
    snapshot_count: int
    update_count: int
    stored_bytes: int


@dataclass(frozen=True, slots=True)
class RepositoryStats:
    rooms: int
    snapshots: int
    updates: int
    bytes: int


def _room_record(room: Room) -> RoomRecord:
    return RoomRecord(
        id=room.id,
        title=room.title,
        created_at=as_utc(room.created_at),
        updated_at=as_utc(room.updated_at),
        pending_label=room.pending_label,
    )


def _snapshot_record(snapshot: Snapshot) -> SnapshotRecord:
    return SnapshotRecord(
        room_id=snapshot.room_id,
        version=snapshot.version,
        payload=bytes(snapshot.payload),
        update_count=snapshot.update_count,
        seq_high=snapshot.seq_high,
        size_bytes=snapshot.size_bytes,
        label=snapshot.label,
        created_at=as_utc(snapshot.created_at),
    )


def _update_record(update: Update) -> UpdateRecord:
    return UpdateRecord(
        seq=update.seq,
        payload=bytes(update.payload),
        client_id=update.client_id,
        created_at=as_utc(update.created_at),
    )


class Repository:
    def __init__(
        self,
        engine: Engine,
        *,
        max_snapshot_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES,
    ) -> None:
        self._engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False, autoflush=False)
        self._max_snapshot_bytes = max_snapshot_bytes
        self._writes = threading.Lock() if engine.dialect.name == "sqlite" else _NullLock()

    async def create_room(self, room_id: str, title: str) -> RoomRecord:
        return await asyncio.to_thread(self._create_room, room_id, title)

    async def ensure_room(self, room_id: str, title: str | None = None) -> tuple[RoomRecord, bool]:
        return await asyncio.to_thread(self._ensure_room, room_id, title)

    async def get_room(self, room_id: str) -> RoomRecord:
        return await asyncio.to_thread(self._get_room, room_id)

    async def touch_room(self, room_id: str) -> None:
        await asyncio.to_thread(self._touch_room, room_id)

    async def set_pending_label(self, room_id: str, label: str | None) -> None:
        await asyncio.to_thread(self._set_pending_label, room_id, label)

    async def count_rooms(self) -> int:
        return await asyncio.to_thread(self._count_rooms)

    async def list_rooms(self, limit: int = 50, offset: int = 0) -> list[RoomSummary]:
        return await asyncio.to_thread(self._list_rooms, limit, offset)

    async def room_summary(self, room_id: str) -> RoomSummary:
        return await asyncio.to_thread(self._room_summary, room_id)

    async def append_update(
        self, room_id: str, payload: bytes, *, client_id: str | None = None
    ) -> int:
        return await asyncio.to_thread(self._append_update, room_id, payload, client_id)

    async def max_seq(self, room_id: str) -> int:
        return await asyncio.to_thread(self._max_seq, room_id)

    async def count_updates(self, room_id: str) -> int:
        return await asyncio.to_thread(self._count_updates, room_id)

    async def updates_since(
        self, room_id: str, since_seq: int, limit: int = 1000
    ) -> list[UpdateRecord]:
        return await asyncio.to_thread(self._updates_since, room_id, since_seq, limit)

    async def latest_snapshot(self, room_id: str) -> SnapshotRecord | None:
        return await asyncio.to_thread(self._latest_snapshot, room_id)

    async def get_snapshot(self, room_id: str, version: int) -> SnapshotRecord:
        return await asyncio.to_thread(self._get_snapshot, room_id, version)

    async def list_snapshots(
        self, room_id: str, limit: int = 20, offset: int = 0
    ) -> tuple[list[SnapshotRecord], int]:
        return await asyncio.to_thread(self._list_snapshots, room_id, limit, offset)

    async def create_snapshot(
        self,
        room_id: str,
        payload: bytes,
        *,
        update_count: int,
        seq_high: int,
        label: str | None = None,
    ) -> SnapshotRecord:
        return await asyncio.to_thread(
            self._create_snapshot, room_id, payload, update_count, seq_high, label
        )

    async def trim_updates(self, room_id: str, through_seq: int) -> int:
        return await asyncio.to_thread(self._trim_updates, room_id, through_seq)

    async def prune_snapshots(self, room_id: str, keep: int) -> int:
        return await asyncio.to_thread(self._prune_snapshots, room_id, keep)

    async def stats(self) -> RepositoryStats:
        return await asyncio.to_thread(self._stats)

    # ------------------------------------------------------------- internals
    def _create_room(self, room_id: str, title: str) -> RoomRecord:
        with self._writes, self._sessions() as session:
            session.add(Room(id=room_id, title=title))
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise RoomExists(f"room {room_id!r} already exists") from exc
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} disappeared after creation")
            return _room_record(room)

    def _ensure_room(self, room_id: str, title: str | None) -> tuple[RoomRecord, bool]:
        with self._writes, self._sessions() as session:
            room = session.get(Room, room_id)
            if room is not None:
                return _room_record(room), False
            session.add(Room(id=room_id, title=title or room_id))
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                room = session.get(Room, room_id)
                if room is None:
                    raise
                return _room_record(room), False
            created = session.get(Room, room_id)
            if created is None:
                raise RoomNotFound(f"room {room_id!r} disappeared after creation")
            return _room_record(created), True

    def _get_room(self, room_id: str) -> RoomRecord:
        with self._sessions() as session:
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} does not exist")
            return _room_record(room)

    def _touch_room(self, room_id: str) -> None:
        with self._writes, self._sessions() as session:
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} does not exist")
            room.updated_at = utc_now()
            session.commit()

    def _set_pending_label(self, room_id: str, label: str | None) -> None:
        with self._writes, self._sessions() as session:
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} does not exist")
            room.pending_label = label
            session.commit()

    def _count_rooms(self) -> int:
        with self._sessions() as session:
            total = session.scalar(select(func.count()).select_from(Room))
            return int(total or 0)

    def _list_rooms(self, limit: int, offset: int) -> list[RoomSummary]:
        snapshot_stats = (
            select(
                Snapshot.room_id.label("room_id"),
                func.max(Snapshot.version).label("latest_version"),
                func.count().label("snapshot_count"),
                func.coalesce(func.sum(Snapshot.size_bytes), 0).label("snapshot_bytes"),
            )
            .group_by(Snapshot.room_id)
            .subquery()
        )
        update_stats = (
            select(
                Update.room_id.label("room_id"),
                func.count().label("update_count"),
                func.coalesce(func.sum(Update.size_bytes), 0).label("update_bytes"),
            )
            .group_by(Update.room_id)
            .subquery()
        )
        statement = (
            select(
                Room,
                func.coalesce(snapshot_stats.c.latest_version, 0),
                func.coalesce(snapshot_stats.c.snapshot_count, 0),
                func.coalesce(update_stats.c.update_count, 0),
                func.coalesce(snapshot_stats.c.snapshot_bytes, 0)
                + func.coalesce(update_stats.c.update_bytes, 0),
            )
            .outerjoin(snapshot_stats, snapshot_stats.c.room_id == Room.id)
            .outerjoin(update_stats, update_stats.c.room_id == Room.id)
            .order_by(Room.updated_at.desc(), Room.id.asc())
            .limit(limit)
            .offset(offset)
        )
        with self._sessions() as session:
            rows = session.execute(statement).all()
        return [
            RoomSummary(
                room=_room_record(row[0]),
                latest_version=int(row[1]),
                snapshot_count=int(row[2]),
                update_count=int(row[3]),
                stored_bytes=int(row[4]),
            )
            for row in rows
        ]

    def _room_summary(self, room_id: str) -> RoomSummary:
        with self._sessions() as session:
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} does not exist")
            latest_version = session.scalar(
                select(func.coalesce(func.max(Snapshot.version), 0)).where(
                    Snapshot.room_id == room_id
                )
            )
            snapshot_count = session.scalar(
                select(func.count()).select_from(Snapshot).where(Snapshot.room_id == room_id)
            )
            update_count = session.scalar(
                select(func.count()).select_from(Update).where(Update.room_id == room_id)
            )
            snapshot_bytes = session.scalar(
                select(func.coalesce(func.sum(Snapshot.size_bytes), 0)).where(
                    Snapshot.room_id == room_id
                )
            )
            update_bytes = session.scalar(
                select(func.coalesce(func.sum(Update.size_bytes), 0)).where(
                    Update.room_id == room_id
                )
            )
        return RoomSummary(
            room=_room_record(room),
            latest_version=int(latest_version or 0),
            snapshot_count=int(snapshot_count or 0),
            update_count=int(update_count or 0),
            stored_bytes=int(snapshot_bytes or 0) + int(update_bytes or 0),
        )

    def _append_update(self, room_id: str, payload: bytes, client_id: str | None) -> int:
        if not payload:
            raise SequenceConflict("refusing to store an empty update")
        with self._writes:
            for _ in range(4):
                with self._sessions() as session:
                    room = session.get(Room, room_id)
                    if room is None:
                        raise RoomNotFound(f"room {room_id!r} does not exist")
                    highest_update = session.scalar(
                        select(func.coalesce(func.max(Update.seq), 0)).where(
                            Update.room_id == room_id
                        )
                    )
                    highest_snapshot = session.scalar(
                        select(func.coalesce(func.max(Snapshot.seq_high), 0)).where(
                            Snapshot.room_id == room_id
                        )
                    )
                    seq = max(int(highest_update or 0), int(highest_snapshot or 0)) + 1
                    if seq > MAX_SAFE_INTEGER:
                        raise SequenceConflict("sequence space exhausted for this room")
                    session.add(
                        Update(
                            room_id=room_id,
                            seq=seq,
                            payload=payload,
                            size_bytes=len(payload),
                            client_id=client_id,
                        )
                    )
                    room.updated_at = utc_now()
                    try:
                        session.commit()
                    except IntegrityError:
                        session.rollback()
                        continue
                    return seq
        raise SequenceConflict("could not allocate a sequence number after 4 attempts")

    def _max_seq(self, room_id: str) -> int:
        with self._sessions() as session:
            highest_update = session.scalar(
                select(func.coalesce(func.max(Update.seq), 0)).where(Update.room_id == room_id)
            )
            highest_snapshot = session.scalar(
                select(func.coalesce(func.max(Snapshot.seq_high), 0)).where(
                    Snapshot.room_id == room_id
                )
            )
            return max(int(highest_update or 0), int(highest_snapshot or 0))

    def _count_updates(self, room_id: str) -> int:
        with self._sessions() as session:
            total = session.scalar(
                select(func.count()).select_from(Update).where(Update.room_id == room_id)
            )
            return int(total or 0)

    def _updates_since(self, room_id: str, since_seq: int, limit: int) -> list[UpdateRecord]:
        statement = (
            select(Update)
            .where(Update.room_id == room_id, Update.seq > since_seq)
            .order_by(Update.seq.asc())
            .limit(limit)
        )
        with self._sessions() as session:
            rows = session.scalars(statement).all()
        return [_update_record(row) for row in rows]

    def _latest_snapshot(self, room_id: str) -> SnapshotRecord | None:
        statement = (
            select(Snapshot)
            .where(Snapshot.room_id == room_id)
            .order_by(Snapshot.version.desc())
            .limit(1)
        )
        with self._sessions() as session:
            row = session.scalar(statement)
        return _snapshot_record(row) if row is not None else None

    def _get_snapshot(self, room_id: str, version: int) -> SnapshotRecord:
        with self._sessions() as session:
            snapshot = session.get(Snapshot, {"room_id": room_id, "version": version})
        if snapshot is None:
            raise SnapshotNotFound(f"snapshot v{version} of room {room_id!r} does not exist")
        return _snapshot_record(snapshot)

    def _list_snapshots(
        self, room_id: str, limit: int, offset: int
    ) -> tuple[list[SnapshotRecord], int]:
        with self._sessions() as session:
            room = session.get(Room, room_id)
            if room is None:
                raise RoomNotFound(f"room {room_id!r} does not exist")
            total = session.scalar(
                select(func.count()).select_from(Snapshot).where(Snapshot.room_id == room_id)
            )
            statement = (
                select(Snapshot)
                .where(Snapshot.room_id == room_id)
                .order_by(Snapshot.version.desc())
                .limit(limit)
                .offset(offset)
            )
            rows = session.scalars(statement).all()
        return [_snapshot_record(row) for row in rows], int(total or 0)

    def _create_snapshot(
        self,
        room_id: str,
        payload: bytes,
        update_count: int,
        seq_high: int,
        label: str | None,
    ) -> SnapshotRecord:
        if not payload:
            raise SnapshotTooLarge("refusing to store an empty snapshot")
        if len(payload) > self._max_snapshot_bytes:
            raise SnapshotTooLarge(
                f"snapshot of {len(payload)} bytes exceeds the "
                f"{self._max_snapshot_bytes} byte limit"
            )
        with self._writes:
            for _ in range(4):
                with self._sessions() as session:
                    room = session.get(Room, room_id)
                    if room is None:
                        raise RoomNotFound(f"room {room_id!r} does not exist")
                    highest = session.scalar(
                        select(func.coalesce(func.max(Snapshot.version), 0)).where(
                            Snapshot.room_id == room_id
                        )
                    )
                    version = int(highest or 0) + 1
                    session.add(
                        Snapshot(
                            room_id=room_id,
                            version=version,
                            payload=payload,
                            update_count=update_count,
                            seq_high=seq_high,
                            size_bytes=len(payload),
                            label=label or room.pending_label,
                        )
                    )
                    room.updated_at = utc_now()
                    room.pending_label = None
                    try:
                        session.commit()
                    except IntegrityError:
                        session.rollback()
                        continue
                    created = session.get(Snapshot, {"room_id": room_id, "version": version})
                    if created is None:
                        raise SnapshotNotFound("snapshot disappeared after creation")
                    return _snapshot_record(created)
        raise SequenceConflict("could not allocate a snapshot version after 4 attempts")

    def _trim_updates(self, room_id: str, through_seq: int) -> int:
        with self._writes, self._sessions() as session:
            result = session.execute(
                delete(Update).where(Update.room_id == room_id, Update.seq <= through_seq)
            )
            session.commit()
            return int(result.rowcount or 0)

    def _prune_snapshots(self, room_id: str, keep: int) -> int:
        if keep < 1:
            raise ValueError("keep must be at least 1")
        keep_versions = (
            select(Snapshot.version)
            .where(Snapshot.room_id == room_id)
            .order_by(Snapshot.version.desc())
            .limit(keep)
        )
        with self._writes, self._sessions() as session:
            result = session.execute(
                delete(Snapshot).where(
                    Snapshot.room_id == room_id, Snapshot.version.not_in(keep_versions)
                )
            )
            session.commit()
            return int(result.rowcount or 0)

    def _stats(self) -> RepositoryStats:
        with self._sessions() as session:
            rooms = session.scalar(select(func.count()).select_from(Room))
            snapshots = session.scalar(select(func.count()).select_from(Snapshot))
            updates = session.scalar(select(func.count()).select_from(Update))
            snapshot_bytes = session.scalar(
                select(func.coalesce(func.sum(Snapshot.size_bytes), 0))
            )
            update_bytes = session.scalar(
                select(func.coalesce(func.sum(Update.size_bytes), 0))
            )
        return RepositoryStats(
            rooms=int(rooms or 0),
            snapshots=int(snapshots or 0),
            updates=int(updates or 0),
            bytes=int(snapshot_bytes or 0) + int(update_bytes or 0),
        )
