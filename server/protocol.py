"""Binary framing for the Yjs sync and awareness protocols.

The relay speaks the same primitive encodings as Yjs/lib0 so a stock Yjs client
can talk to it:

    varuint    = unsigned LEB128, capped at Number.MAX_SAFE_INTEGER
    varbytes   = varuint byte length followed by raw bytes
    frame      = varuint message type + payload
    sync       = varuint subtype (0 step1, 1 step2, 2 update) + varbytes blob
    awareness  = varuint client count, then per client:
                 varuint clientID + varuint clock + varbytes JSON state

Awareness JSON is the y-protocols shape:

    {"user": {"name": "Ada", "color": "#2563eb"},
     "cursor": {"anchor": 12, "head": 18}}

Compacted snapshots store the raw Yjs updates that build a document:

    b"CLS1" + varuint count + count * varbytes(update)

Snapshots are independent of arrival order because Yjs updates are commutative:
applying a set of updates in any order yields the same document.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from server.errors import FrameTooLarge, ProtocolError

MESSAGE_SYNC = 0
MESSAGE_AWARENESS = 1
MESSAGE_CONTROL = 2

MESSAGE_NAMES = {
    MESSAGE_SYNC: "sync",
    MESSAGE_AWARENESS: "awareness",
    MESSAGE_CONTROL: "control",
}

SYNC_STEP1 = 0
SYNC_STEP2 = 1
SYNC_UPDATE = 2

SYNC_NAMES = {SYNC_STEP1: "step1", SYNC_STEP2: "step2", SYNC_UPDATE: "update"}

MAX_SAFE_INTEGER = 2**53 - 1
MAX_AWARENESS_CLIENTS = 512
MAX_AWARENESS_STATE_BYTES = 8 * 1024
MAX_STATE_VECTOR_ENTRIES = 65_536
MAX_CONTROL_BYTES = 64 * 1024
MAX_SNAPSHOT_UPDATES = 1_000_000
SNAPSHOT_MAGIC = b"CLS1"


@dataclass(frozen=True, slots=True)
class AwarenessEntry:
    client_id: int
    clock: int
    state: dict[str, Any] | None


def write_var_uint(value: int) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError("varuint expects an integer")
    if value < 0 or value > MAX_SAFE_INTEGER:
        raise ProtocolError(f"varuint out of range: {value}")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def read_var_uint(data: bytes, offset: int = 0) -> tuple[int, int]:
    result = 0
    shift = 0
    for _ in range(8):
        if offset >= len(data):
            raise ProtocolError("truncated varuint")
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            if result > MAX_SAFE_INTEGER:
                raise ProtocolError("varuint exceeds the safe integer range")
            return result, offset
        shift += 7
    raise ProtocolError("varuint is too long")


def write_var_bytes(value: bytes) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise ProtocolError("varbytes expects bytes")
    blob = bytes(value)
    return write_var_uint(len(blob)) + blob


def read_var_bytes(data: bytes, offset: int = 0) -> tuple[bytes, int]:
    length, offset = read_var_uint(data, offset)
    end = offset + length
    if end > len(data):
        raise ProtocolError("truncated varbytes")
    return data[offset:end], end


def _require_consumed(data: bytes, offset: int, label: str) -> None:
    if offset != len(data):
        raise ProtocolError(f"{label} has {len(data) - offset} trailing bytes")


def encode_frame(message_type: int, payload: bytes) -> bytes:
    if message_type not in MESSAGE_NAMES:
        raise ProtocolError(f"unknown message type {message_type}")
    return write_var_uint(message_type) + payload


def decode_frame(data: bytes, max_bytes: int) -> tuple[int, bytes]:
    if not data:
        raise ProtocolError("empty frame")
    if len(data) > max_bytes:
        raise FrameTooLarge(f"frame of {len(data)} bytes exceeds the {max_bytes} byte limit")
    message_type, offset = read_var_uint(data, 0)
    if message_type not in MESSAGE_NAMES:
        raise ProtocolError(f"unknown message type {message_type}")
    return message_type, data[offset:]


def sync_frame(subtype: int, blob: bytes) -> bytes:
    if subtype not in SYNC_NAMES:
        raise ProtocolError(f"unknown sync subtype {subtype}")
    return encode_frame(MESSAGE_SYNC, write_var_uint(subtype) + write_var_bytes(blob))


def decode_sync(payload: bytes) -> tuple[int, bytes]:
    subtype, offset = read_var_uint(payload, 0)
    if subtype not in SYNC_NAMES:
        raise ProtocolError(f"unknown sync subtype {subtype}")
    blob, offset = read_var_bytes(payload, offset)
    _require_consumed(payload, offset, "sync frame")
    return subtype, blob


def step1_frame(state_vector: bytes) -> bytes:
    return sync_frame(SYNC_STEP1, state_vector)


def step2_frame(update: bytes) -> bytes:
    return sync_frame(SYNC_STEP2, update)


def update_frame(update: bytes) -> bytes:
    return sync_frame(SYNC_UPDATE, update)


def decode_step1(state_vector: bytes) -> dict[int, int]:
    return decode_state_vector(state_vector)


def encode_state_vector(vector: Mapping[int, int]) -> bytes:
    if len(vector) > MAX_STATE_VECTOR_ENTRIES:
        raise ProtocolError("state vector has too many entries")
    out = bytearray(write_var_uint(len(vector)))
    for client_id, clock in vector.items():
        if not isinstance(client_id, int) or client_id < 0 or client_id > 2**32 - 1:
            raise ProtocolError("state vector client id out of range")
        if not isinstance(clock, int) or clock < 0 or clock > MAX_SAFE_INTEGER:
            raise ProtocolError("state vector clock out of range")
        out += write_var_uint(client_id)
        out += write_var_uint(clock)
    return bytes(out)


def decode_state_vector(blob: bytes) -> dict[int, int]:
    count, offset = read_var_uint(blob, 0)
    if count > MAX_STATE_VECTOR_ENTRIES:
        raise ProtocolError("state vector has too many entries")
    vector: dict[int, int] = {}
    for _ in range(count):
        client_id, offset = read_var_uint(blob, offset)
        clock, offset = read_var_uint(blob, offset)
        if client_id > 2**32 - 1:
            raise ProtocolError("state vector client id out of range")
        vector[client_id] = clock
    _require_consumed(blob, offset, "state vector")
    return vector


def encode_awareness(entries: Iterable[AwarenessEntry]) -> bytes:
    items = list(entries)
    if len(items) > MAX_AWARENESS_CLIENTS:
        raise ProtocolError("awareness update has too many clients")
    out = bytearray(write_var_uint(len(items)))
    for entry in items:
        if entry.client_id < 0 or entry.client_id > 2**32 - 1:
            raise ProtocolError("awareness client id out of range")
        if entry.clock < 0 or entry.clock > MAX_SAFE_INTEGER:
            raise ProtocolError("awareness clock out of range")
        if entry.state is None:
            encoded = b"null"
        else:
            try:
                encoded = json.dumps(entry.state, ensure_ascii=False, separators=(",", ":")).encode()
            except (TypeError, ValueError) as exc:
                raise ProtocolError("awareness state is not JSON serialisable") from exc
            if len(encoded) > MAX_AWARENESS_STATE_BYTES:
                raise ProtocolError("awareness state is too large")
        out += write_var_uint(entry.client_id)
        out += write_var_uint(entry.clock)
        out += write_var_bytes(encoded)
    return bytes(out)


def decode_awareness(payload: bytes) -> dict[int, AwarenessEntry]:
    count, offset = read_var_uint(payload, 0)
    if count > MAX_AWARENESS_CLIENTS:
        raise ProtocolError("awareness update has too many clients")
    entries: dict[int, AwarenessEntry] = {}
    for _ in range(count):
        client_id, offset = read_var_uint(payload, offset)
        if client_id > 2**32 - 1:
            raise ProtocolError("awareness client id out of range")
        clock, offset = read_var_uint(payload, offset)
        raw, offset = read_var_bytes(payload, offset)
        if len(raw) > MAX_AWARENESS_STATE_BYTES:
            raise ProtocolError("awareness state is too large")
        try:
            state = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError("awareness state is not valid JSON") from exc
        if state is not None and not isinstance(state, dict):
            raise ProtocolError("awareness state must be a JSON object or null")
        if client_id in entries:
            raise ProtocolError("awareness update repeats a client id")
        entries[client_id] = AwarenessEntry(client_id=client_id, clock=clock, state=state)
    _require_consumed(payload, offset, "awareness frame")
    return entries


def awareness_frame(entries: Iterable[AwarenessEntry]) -> bytes:
    return encode_frame(MESSAGE_AWARENESS, encode_awareness(entries))


def control_frame(payload: Mapping[str, Any]) -> bytes:
    try:
        raw = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError("control payload is not JSON serialisable") from exc
    if len(raw) > MAX_CONTROL_BYTES:
        raise ProtocolError("control payload is too large")
    return encode_frame(MESSAGE_CONTROL, raw)


def decode_control(payload: bytes) -> dict[str, Any]:
    if len(payload) > MAX_CONTROL_BYTES:
        raise ProtocolError("control payload is too large")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("control payload is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProtocolError("control payload must be a JSON object")
    return data


def encode_snapshot_payload(updates: Iterable[bytes]) -> bytes:
    items = list(updates)
    if len(items) > MAX_SNAPSHOT_UPDATES:
        raise ProtocolError("snapshot has too many updates")
    out = bytearray(SNAPSHOT_MAGIC)
    out += write_var_uint(len(items))
    for update in items:
        if not update:
            raise ProtocolError("snapshot contains an empty update")
        out += write_var_bytes(update)
    return bytes(out)


def decode_snapshot_payload(payload: bytes) -> list[bytes]:
    if not isinstance(payload, bytes) or not payload.startswith(SNAPSHOT_MAGIC):
        raise ProtocolError("snapshot payload has an unknown header")
    offset = len(SNAPSHOT_MAGIC)
    count, offset = read_var_uint(payload, offset)
    if count > MAX_SNAPSHOT_UPDATES:
        raise ProtocolError("snapshot has too many updates")
    updates: list[bytes] = []
    for _ in range(count):
        update, offset = read_var_bytes(payload, offset)
        if not update:
            raise ProtocolError("snapshot contains an empty update")
        updates.append(update)
    _require_consumed(payload, offset, "snapshot payload")
    return updates
