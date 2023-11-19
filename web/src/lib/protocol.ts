/**
 * Binary framing for the scratchpad relay.
 *
 * The wire format mirrors the primitives used by Yjs/lib0 so stock Yjs updates
 * can travel unchanged:
 *
 *   varuint  = unsigned LEB128 (<= Number.MAX_SAFE_INTEGER)
 *   varbytes = varuint length + raw bytes
 *   frame    = varuint type + payload
 *   sync     = varuint subtype (1 = step2, 2 = update) + varbytes update
 */

export const MESSAGE_SYNC = 0;
export const MESSAGE_AWARENESS = 1;
export const MESSAGE_CONTROL = 2;

export const SYNC_STEP1 = 0;
export const SYNC_STEP2 = 1;
export const SYNC_UPDATE = 2;

const MAX_SAFE_INTEGER = Number.MAX_SAFE_INTEGER;

export class ProtocolError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ProtocolError";
  }
}

export function writeVarUint(value: number): Uint8Array {
  if (!Number.isInteger(value) || value < 0 || value > MAX_SAFE_INTEGER) {
    throw new ProtocolError(`varuint out of range: ${value}`);
  }
  const out: number[] = [];
  let remaining = value;
  do {
    let byte = remaining % 128;
    remaining = Math.floor(remaining / 128);
    if (remaining > 0) byte |= 0x80;
    out.push(byte);
  } while (remaining > 0);
  return Uint8Array.from(out);
}

export function readVarUint(data: Uint8Array, offset = 0): [number, number] {
  let result = 0;
  let shift = 1;
  let cursor = offset;
  for (let index = 0; index < 8; index += 1) {
    if (cursor >= data.length) throw new ProtocolError("truncated varuint");
    const byte = data[cursor];
    cursor += 1;
    result += (byte & 0x7f) * shift;
    if ((byte & 0x80) === 0) {
      if (result > MAX_SAFE_INTEGER) throw new ProtocolError("varuint exceeds safe integer");
      return [result, cursor];
    }
    shift *= 128;
  }
  throw new ProtocolError("varuint is too long");
}

export function concatBytes(...chunks: Uint8Array[]): Uint8Array {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

export function writeVarBytes(value: Uint8Array): Uint8Array {
  return concatBytes(writeVarUint(value.length), value);
}

export function readVarBytes(data: Uint8Array, offset = 0): [Uint8Array, number] {
  const [length, cursor] = readVarUint(data, offset);
  const end = cursor + length;
  if (end > data.length) throw new ProtocolError("truncated varbytes");
  return [data.slice(cursor, end), end];
}

export function encodeFrame(type: number, payload: Uint8Array): Uint8Array {
  return concatBytes(writeVarUint(type), payload);
}

export function decodeFrame(data: Uint8Array): { type: number; payload: Uint8Array } {
  const [type, offset] = readVarUint(data, 0);
  return { type, payload: data.slice(offset) };
}

export function encodeSyncUpdate(update: Uint8Array): Uint8Array {
  return encodeFrame(MESSAGE_SYNC, concatBytes(writeVarUint(SYNC_UPDATE), writeVarBytes(update)));
}

export function encodeSyncStep1(stateVector: Uint8Array): Uint8Array {
  return encodeFrame(MESSAGE_SYNC, concatBytes(writeVarUint(SYNC_STEP1), writeVarBytes(stateVector)));
}

export function decodeSync(payload: Uint8Array): { subtype: number; update: Uint8Array } {
  const [subtype, offset] = readVarUint(payload, 0);
  const [update] = readVarBytes(payload, offset);
  return { subtype, update };
}

export interface AwarenessState {
  clientId: number;
  clock: number;
  state: Record<string, unknown> | null;
}

export function encodeAwareness(states: AwarenessState[]): Uint8Array {
  const encoder = new TextEncoder();
  const chunks: Uint8Array[] = [writeVarUint(states.length)];
  for (const entry of states) {
    const json = entry.state === null ? new Uint8Array() : encoder.encode(JSON.stringify(entry.state));
    chunks.push(writeVarUint(entry.clientId), writeVarUint(entry.clock), writeVarBytes(json));
  }
  return encodeFrame(MESSAGE_AWARENESS, concatBytes(...chunks));
}

export function decodeAwareness(payload: Uint8Array): AwarenessState[] {
  const decoder = new TextDecoder();
  const [count, start] = readVarUint(payload, 0);
  if (count > 512) throw new ProtocolError("too many awareness clients");
  const states: AwarenessState[] = [];
  let offset = start;
  for (let index = 0; index < count; index += 1) {
    const [clientId, afterClient] = readVarUint(payload, offset);
    const [clock, afterClock] = readVarUint(payload, afterClient);
    const [raw, afterState] = readVarBytes(payload, afterClock);
    offset = afterState;
    let state: Record<string, unknown> | null = null;
    if (raw.length > 0) {
      const parsed: unknown = JSON.parse(decoder.decode(raw));
      if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
        state = parsed as Record<string, unknown>;
      }
    }
    states.push({ clientId, clock, state });
  }
  return states;
}

export function encodeControl(message: Record<string, unknown>): Uint8Array {
  return encodeFrame(MESSAGE_CONTROL, new TextEncoder().encode(JSON.stringify(message)));
}

export function decodeControl(payload: Uint8Array): Record<string, unknown> {
  const parsed: unknown = JSON.parse(new TextDecoder().decode(payload));
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new ProtocolError("control payload must be a JSON object");
  }
  return parsed as Record<string, unknown>;
}
