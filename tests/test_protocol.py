"""Wire format tests, including exact vectors shared with the TypeScript codec."""

from __future__ import annotations

import pytest

from server.errors import FrameTooLarge, ProtocolError
from server.protocol import (
    MESSAGE_AWARENESS,
    MESSAGE_CONTROL,
    MESSAGE_SYNC,
    AwarenessEntry,
    awareness_frame,
    control_frame,
    decode_awareness,
    decode_control,
    decode_frame,
    decode_snapshot_payload,
    decode_state_vector,
    decode_sync,
    encode_awareness,
    encode_frame,
    encode_snapshot_payload,
    encode_state_vector,
    read_var_bytes,
    read_var_uint,
    step1_frame,
    sync_frame,
    update_frame,
    write_var_bytes,
    write_var_uint,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, b"\x00"),
        (1, b"\x01"),
        (127, b"\x7f"),
        (128, b"\x80\x01"),
        (300, b"\xac\x02"),
        (16383, b"\xff\x7f"),
        (16384, b"\x80\x80\x01"),
    ],
)
def test_varuint_known_vectors(value: int, expected: bytes) -> None:
    assert write_var_uint(value) == expected
    assert read_var_uint(expected) == (value, len(expected))


def test_varuint_roundtrips_large_values() -> None:
    for value in (2**32, 2**40 + 17, 2**53 - 1):
        encoded = write_var_uint(value)
        assert read_var_uint(encoded) == (value, len(encoded))


@pytest.mark.parametrize("value", [-1, 2**53, True, 1.5, "3"])
def test_varuint_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ProtocolError):
        write_var_uint(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("blob", [b"\x80", b"\x80" * 8, b"\xff" * 9])
def test_varuint_rejects_truncated_or_overlong_input(blob: bytes) -> None:
    with pytest.raises(ProtocolError):
        read_var_uint(blob)


def test_varbytes_roundtrip_and_validation() -> None:
    encoded = write_var_bytes(b"hello")
    assert read_var_bytes(encoded) == (b"hello", len(encoded))
    with pytest.raises(ProtocolError):
        read_var_bytes(b"\x05ab")
    with pytest.raises(ProtocolError):
        write_var_bytes("text")  # type: ignore[arg-type]


def test_frame_codec_and_limits() -> None:
    frame = encode_frame(MESSAGE_SYNC, b"payload")
    assert frame == b"\x00payload"
    assert decode_frame(frame, 100) == (MESSAGE_SYNC, b"payload")
    with pytest.raises(ProtocolError):
        decode_frame(b"", 10)
    with pytest.raises(ProtocolError):
        decode_frame(b"\x07abc", 10)
    with pytest.raises(FrameTooLarge):
        decode_frame(frame, 2)
    with pytest.raises(ProtocolError):
        encode_frame(9, b"x")


def test_sync_frame_layout_matches_lib0() -> None:
    assert step1_frame(encode_state_vector({})) == b"\x00\x00\x01\x00"
    assert update_frame(b"abc") == b"\x00\x02\x03abc"
    assert sync_frame(1, b"\x01") == b"\x00\x01\x01\x01"


def test_sync_frame_decoder_is_strict() -> None:
    assert decode_sync(b"\x02\x03abc") == (2, b"abc")
    with pytest.raises(ProtocolError):
        decode_sync(b"\x09\x00")
    with pytest.raises(ProtocolError):
        decode_sync(b"\x02\x03abc\x00")
    with pytest.raises(ProtocolError):
        decode_sync(b"\x02\x05ab")


def test_state_vector_roundtrip() -> None:
    vector = {1: 1, 42: 7, 2**32 - 1: 99}
    encoded = encode_state_vector(vector)
    assert decode_state_vector(encoded) == vector
    assert encode_state_vector({}) == b"\x00"
    with pytest.raises(ProtocolError):
        decode_state_vector(b"\x01\x01")
    with pytest.raises(ProtocolError):
        decode_state_vector(b"\x00\x00")


def test_awareness_known_vector_for_null_state() -> None:
    frame = awareness_frame([AwarenessEntry(client_id=1, clock=1, state=None)])
    assert frame == b"\x01\x01\x01\x01\x04null"
    assert awareness_frame([]) == b"\x01\x00"


def test_awareness_roundtrip_preserves_state() -> None:
    state = {
        "user": {"name": "Ada", "color": "#2563eb"},
        "cursor": {"anchor": 4, "head": 9},
    }
    payload = encode_awareness([AwarenessEntry(77, 3, state)])
    decoded = decode_awareness(payload)
    assert decoded[77].state == state
    assert decoded[77].clock == 3


@pytest.mark.parametrize(
    "payload",
    [
        b"\x01\x01\x01\x01\x01{",  # invalid JSON
        b"\x01\x01\x01\x01\x02[]",  # JSON array, not an object
        b"\x02\x01\x01\x00",  # duplicate client id
        b"\x01\x01\x01\x02\x04ok",  # truncated state
        b"\x00\x00",  # trailing byte
    ],
)
def test_awareness_decoder_rejects_malformed_frames(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        decode_awareness(payload)


def test_awareness_encoder_rejects_oversized_state() -> None:
    big = {"user": {"name": "x" * 9000}}
    with pytest.raises(ProtocolError):
        encode_awareness([AwarenessEntry(1, 1, big)])


def test_control_frames_are_compact_json() -> None:
    frame = control_frame({"type": "applied", "seq": 3})
    assert frame.startswith(bytes([MESSAGE_CONTROL]))
    kind, payload = decode_frame(frame, 100)
    assert kind == MESSAGE_CONTROL
    assert decode_control(payload) == {"type": "applied", "seq": 3}
    with pytest.raises(ProtocolError):
        decode_control(b"[]")
    with pytest.raises(ProtocolError):
        decode_control(b"\xff")
    with pytest.raises(ProtocolError):
        control_frame({"type": "x", "blob": "y" * 70_000})


def test_snapshot_payload_roundtrip() -> None:
    updates = [b"first-update", b"second-update", b"\x00\x01"]
    payload = encode_snapshot_payload(updates)
    assert payload.startswith(b"CLS1")
    assert decode_snapshot_payload(payload) == updates
    assert encode_snapshot_payload([]) == b"CLS1\x00"
    assert decode_snapshot_payload(b"CLS1\x00") == []


@pytest.mark.parametrize(
    "payload",
    [
        b"XXXX\x00",
        b"CLS1",
        b"CLS1\x01\x00",
        b"CLS1\x01\x00\x00",
        b"CLS1\x00\x00",
    ],
)
def test_snapshot_payload_rejects_corruption(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        decode_snapshot_payload(payload)


def test_awareness_message_type_constant_is_stable() -> None:
    assert MESSAGE_AWARENESS == 1
    assert decode_frame(awareness_frame([]), 64)[0] == MESSAGE_AWARENESS
