"""SQLAlchemy schema for rooms, the CRDT update log and compacted snapshots.

Design notes:

* Updates are appended with a per-room monotonically increasing sequence number.
  The relay assigns the number, never the client, so replay is deterministic.
* A snapshot stores every Yjs update needed to rebuild the document, encoded
  with the framed format from server.protocol. Snapshots are therefore
  independent of client clocks and do not depend on earlier versions.
* Raw updates older than the newest snapshot are deleted after a flush; the
  snapshot is the durable, compacted representation.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model in this module."""


class Room(Base):
    __tablename__ = "rooms"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
    pending_label: Mapped[str | None] = mapped_column(String(120), nullable=True)

    snapshots: Mapped[list[Snapshot]] = relationship(
        back_populates="room",
        cascade="all, delete-orphan",
        order_by="Snapshot.version",
    )
    updates: Mapped[list[Update]] = relationship(
        back_populates="room",
        cascade="all, delete-orphan",
        order_by="Update.seq",
    )


class Snapshot(Base):
    __tablename__ = "snapshots"

    room_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    update_count: Mapped[int] = mapped_column(Integer, nullable=False)
    seq_high: Mapped[int] = mapped_column(Integer, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    room: Mapped[Room] = relationship(back_populates="snapshots")


class Update(Base):
    __tablename__ = "updates"
    __table_args__ = (
        UniqueConstraint("room_id", "seq", name="uq_updates_room_seq"),
        Index("ix_updates_room_seq", "room_id", "seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    room_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    client_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    room: Mapped[Room] = relationship(back_populates="updates")
