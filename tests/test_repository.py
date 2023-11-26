"""Repository behaviour against a real SQLite file."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from server.config import Settings
from server.db import create_engine, create_schema, dispose
from server.errors import (
    RoomExists,
    RoomNotFound,
    SequenceConflict,
    SnapshotNotFound,
    SnapshotTooLarge,
)
from server.protocol import encode_snapshot_payload
from server.repository import Repository


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    settings = Settings.from_env({"DATABASE_URL": f"sqlite:///{tmp_path / 'repo.db'}"})
    engine = create_engine(settings)
    asyncio.run(create_schema(engine))
    yield Repository(engine)
    asyncio.run(dispose(engine))


async def test_room_lifecycle(repository: Repository) -> None:
    created = await repository.create_room("alpha", "Alpha Room")
    assert created.id == "alpha"
    assert created.title == "Alpha Room"
    fetched = await repository.get_room("alpha")
    assert fetched.created_at.tzinfo is not None
    with pytest.raises(RoomExists):
        await repository.create_room("alpha", "Duplicate")
    with pytest.raises(RoomNotFound):
        await repository.get_room("missing")


async def test_ensure_room_is_idempotent(repository: Repository) -> None:
    first, created = await repository.ensure_room("beta", "Beta")
    assert created is True and first.title == "Beta"
    second, created_again = await repository.ensure_room("beta", "Ignored")
    assert created_again is False
    assert second.title == "Beta"


async def test_list_rooms_orders_by_recent_activity(repository: Repository) -> None:
    await repository.create_room("one", "One")
    await repository.create_room("two", "Two")
    await repository.append_update("one", b"u1", client_id="client-a")
    listings = await repository.list_rooms()
    assert [summary.room.id for summary in listings] == ["one", "two"]
    assert listings[0].update_count == 1
    assert listings[0].stored_bytes == len(b"u1")


async def test_list_rooms_pagination(repository: Repository) -> None:
    for index in range(5):
        await repository.create_room(f"room-{index}", f"Room {index}")
        await asyncio.sleep(0.002)
    assert await repository.count_rooms() == 5
    page = await repository.list_rooms(limit=2, offset=1)
    assert len(page) == 2
    assert [summary.room.id for summary in page] == ["room-3", "room-2"]


async def test_room_summary_aggregates_snapshots_and_updates(repository: Repository) -> None:
    await repository.ensure_room("gamma", "Gamma")
    await repository.append_update("gamma", b"abc")
    await repository.create_snapshot(
        "gamma", encode_snapshot_payload([b"abc"]), update_count=1, seq_high=1
    )
    await repository.append_update("gamma", b"def")
    summary = await repository.room_summary("gamma")
    assert summary.latest_version == 1
    assert summary.snapshot_count == 1
    assert summary.update_count == 2
    assert summary.stored_bytes >= len(b"def")
    with pytest.raises(RoomNotFound):
        await repository.room_summary("nope")


async def test_append_update_allocates_sequences(repository: Repository) -> None:
    await repository.ensure_room("delta", "Delta")
    assert await repository.append_update("delta", b"one") == 1
    assert await repository.append_update("delta", b"two", client_id="c1") == 2
    rows = await repository.updates_since("delta", 0)
    assert [row.seq for row in rows] == [1, 2]
    assert rows[1].client_id == "c1"
    assert await repository.updates_since("delta", 1) == [rows[1]]
    assert (await repository.updates_since("delta", 0, limit=1))[0].seq == 1
    assert await repository.count_updates("delta") == 2
    assert await repository.max_seq("delta") == 2


async def test_append_update_rejects_empty_and_unknown_rooms(repository: Repository) -> None:
    with pytest.raises(SequenceConflict):
        await repository.append_update("delta", b"")
    with pytest.raises(RoomNotFound):
        await repository.append_update("ghost", b"data")


async def test_sequence_stays_monotonic_after_compaction(repository: Repository) -> None:
    await repository.ensure_room("epsilon", "Epsilon")
    assert await repository.append_update("epsilon", b"one") == 1
    await repository.create_snapshot(
        "epsilon",
        encode_snapshot_payload([b"one"]),
        update_count=1,
        seq_high=1,
    )
    await repository.trim_updates("epsilon", 1)
    assert await repository.count_updates("epsilon") == 0
    assert await repository.max_seq("epsilon") == 1
    assert await repository.append_update("epsilon", b"two") == 2


async def test_snapshot_versions_payloads_and_labels(repository: Repository) -> None:
    await repository.ensure_room("zeta", "Zeta")
    first = await repository.create_snapshot(
        "zeta", encode_snapshot_payload([b"u1"]), update_count=1, seq_high=1, label="draft"
    )
    assert (first.version, first.label, first.seq_high) == (1, "draft", 1)
    await repository.set_pending_label("zeta", "restored from v1")
    second = await repository.create_snapshot(
        "zeta", encode_snapshot_payload([b"u1", b"u2"]), update_count=2, seq_high=2
    )
    assert second.version == 2
    assert second.label == "restored from v1"
    fetched = await repository.get_snapshot("zeta", 2)
    assert fetched.payload == encode_snapshot_payload([b"u1", b"u2"])
    assert await repository.latest_snapshot("zeta") == fetched
    with pytest.raises(SnapshotNotFound):
        await repository.get_snapshot("zeta", 9)
    with pytest.raises(SnapshotNotFound):
        await repository.get_snapshot("missing", 1)


async def test_snapshot_rejects_empty_and_oversized_payloads(tmp_path: Path) -> None:
    settings = Settings.from_env({"DATABASE_URL": f"sqlite:///{tmp_path / 'small.db'}"})
    engine = create_engine(settings)
    await create_schema(engine)
    limited = Repository(engine, max_snapshot_bytes=16)
    await limited.ensure_room("tiny", "Tiny")
    with pytest.raises(SnapshotTooLarge):
        await limited.create_snapshot("tiny", b"", update_count=0, seq_high=0)
    with pytest.raises(SnapshotTooLarge):
        await limited.create_snapshot(
            "tiny", encode_snapshot_payload([b"x" * 32]), update_count=1, seq_high=1
        )
    await dispose(engine)


async def test_list_snapshots_pagination(repository: Repository) -> None:
    await repository.ensure_room("eta", "Eta")
    for version in range(1, 4):
        await repository.create_snapshot(
            "eta",
            encode_snapshot_payload([b"x" * version]),
            update_count=version,
            seq_high=version,
        )
    items, total = await repository.list_snapshots("eta", limit=2, offset=0)
    assert total == 3
    assert [item.version for item in items] == [3, 2]
    items, total = await repository.list_snapshots("eta", limit=2, offset=2)
    assert [item.version for item in items] == [1]
    with pytest.raises(RoomNotFound):
        await repository.list_snapshots("ghost")


async def test_trim_and_prune(repository: Repository) -> None:
    await repository.ensure_room("theta", "Theta")
    for seq in range(1, 4):
        await repository.append_update("theta", f"u{seq}".encode())
    assert await repository.trim_updates("theta", 2) == 2
    assert [row.seq for row in await repository.updates_since("theta", 0)] == [3]
    for version in range(1, 4):
        await repository.create_snapshot(
            "theta",
            encode_snapshot_payload([f"s{version}".encode()]),
            update_count=1,
            seq_high=version,
        )
    assert await repository.prune_snapshots("theta", keep=2) == 1
    items, total = await repository.list_snapshots("theta")
    assert total == 2
    assert [item.version for item in items] == [3, 2]
    with pytest.raises(ValueError):
        await repository.prune_snapshots("theta", keep=0)


async def test_stats_and_touch(repository: Repository) -> None:
    assert (await repository.stats()).rooms == 0
    await repository.create_room("iota", "Iota")
    await repository.append_update("iota", b"abcdef")
    await repository.create_snapshot(
        "iota", encode_snapshot_payload([b"abcdef"]), update_count=1, seq_high=1
    )
    before = (await repository.get_room("iota")).updated_at
    await repository.touch_room("iota")
    after = (await repository.get_room("iota")).updated_at
    assert after >= before
    stats = await repository.stats()
    assert (stats.rooms, stats.snapshots) == (1, 1)
    assert stats.bytes > 0
    with pytest.raises(RoomNotFound):
        await repository.touch_room("ghost")


async def test_data_survives_a_new_engine(repository: Repository, tmp_path: Path) -> None:
    await repository.ensure_room("kappa", "Kappa")
    await repository.append_update("kappa", b"persisted")
    await repository.create_snapshot(
        "kappa", encode_snapshot_payload([b"persisted"]), update_count=1, seq_high=1
    )
    settings = Settings.from_env({"DATABASE_URL": f"sqlite:///{tmp_path / 'repo.db'}"})
    second_engine = create_engine(settings)
    reopened = Repository(second_engine)
    try:
        snapshot = await reopened.latest_snapshot("kappa")
        assert snapshot is not None
        assert snapshot.payload == encode_snapshot_payload([b"persisted"])
        assert await reopened.get_room("kappa") is not None
    finally:
        await dispose(second_engine)
