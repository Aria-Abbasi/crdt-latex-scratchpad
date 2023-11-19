import { readVarBytes, readVarUint } from "./protocol";

const MAGIC = [0x43, 0x4c, 0x53, 0x31]; // "CLS1"

/** Decode the compacted snapshot payload returned by the restore endpoint. */
export function decodeSnapshotPayload(payload: Uint8Array): Uint8Array[] {
  if (payload.length < 4 || !MAGIC.every((byte, index) => payload[index] === byte)) {
    throw new Error("snapshot payload is missing the CLS1 magic header");
  }
  const [count, start] = readVarUint(payload, 4);
  const updates: Uint8Array[] = [];
  let offset = start;
  for (let index = 0; index < count; index += 1) {
    const [update, next] = readVarBytes(payload, offset);
    updates.push(update);
    offset = next;
  }
  if (offset !== payload.length) throw new Error("snapshot payload has trailing bytes");
  return updates;
}
