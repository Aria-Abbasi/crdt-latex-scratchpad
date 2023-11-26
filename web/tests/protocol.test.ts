import { describe, expect, it } from "vitest";

import {
  MESSAGE_SYNC,
  SYNC_UPDATE,
  decodeAwareness,
  decodeFrame,
  decodeSync,
  encodeAwareness,
  encodeFrame,
  encodeSyncUpdate,
  readVarBytes,
  readVarUint,
  writeVarBytes,
  writeVarUint,
} from "../src/lib/protocol";
import { decodeSnapshotPayload } from "../src/lib/snapshot";

describe("varuint", () => {
  it("round-trips boundary values", () => {
    for (const value of [0, 1, 127, 128, 300, 16384, 1_000_000, Number.MAX_SAFE_INTEGER]) {
      const encoded = writeVarUint(value);
      const [decoded, offset] = readVarUint(encoded);
      expect(decoded).toBe(value);
      expect(offset).toBe(encoded.length);
    }
  });

  it("rejects negative and non-integer values", () => {
    expect(() => writeVarUint(-1)).toThrow();
    expect(() => writeVarUint(1.5)).toThrow();
  });
});

describe("varbytes and frames", () => {
  it("round-trips arbitrary bytes", () => {
    const payload = new Uint8Array([0, 255, 1, 2, 3, 128]);
    const [decoded, offset] = readVarBytes(writeVarBytes(payload));
    expect(Array.from(decoded)).toEqual(Array.from(payload));
    expect(offset).toBe(writeVarBytes(payload).length);
  });

  it("encodes and decodes a sync update frame", () => {
    const update = new Uint8Array([9, 8, 7]);
    const frame = encodeSyncUpdate(update);
    const decoded = decodeFrame(frame);
    expect(decoded.type).toBe(MESSAGE_SYNC);
    const sync = decodeSync(decoded.payload);
    expect(sync.subtype).toBe(SYNC_UPDATE);
    expect(Array.from(sync.update)).toEqual([9, 8, 7]);
  });

  it("encodes control frames as JSON", () => {
    const frame = encodeFrame(2, new TextEncoder().encode(JSON.stringify({ type: "hello" })));
    expect(decodeFrame(frame).type).toBe(2);
  });
});

describe("awareness", () => {
  it("round-trips presence state", () => {
    const frame = encodeAwareness([
      { clientId: 42, clock: 3, state: { user: { name: "Ada", color: "#fff" }, cursor: { anchor: 1, head: 2 } } },
      { clientId: 43, clock: 1, state: null },
    ]);
    const decoded = decodeFrame(frame);
    expect(decoded.type).toBe(1);
    const states = decodeAwareness(decoded.payload);
    expect(states).toHaveLength(2);
    expect(states[0].clientId).toBe(42);
    expect((states[0].state as { user: { name: string } }).user.name).toBe("Ada");
    expect(states[1].state).toBeNull();
  });
});

describe("snapshot payload", () => {
  it("decodes CLS1 payloads", () => {
    const first = new Uint8Array([1, 2]);
    const second = new Uint8Array([3]);
    const payload = new Uint8Array([
      0x43, 0x4c, 0x53, 0x31,
      ...writeVarUint(2),
      ...writeVarBytes(first),
      ...writeVarBytes(second),
    ]);
    const updates = decodeSnapshotPayload(payload);
    expect(updates).toHaveLength(2);
    expect(Array.from(updates[0])).toEqual([1, 2]);
    expect(Array.from(updates[1])).toEqual([3]);
  });

  it("rejects payloads without the magic header", () => {
    expect(() => decodeSnapshotPayload(new Uint8Array([1, 2, 3]))).toThrow(/CLS1/);
  });
});
