import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as Y from "yjs";

import {
  MESSAGE_SYNC,
  SYNC_UPDATE,
  decodeFrame,
  decodeSync,
  encodeControl,
} from "../src/lib/protocol";
import { RoomProvider } from "../src/lib/provider";

const PUMP_MS = 12;

class FakeSocket {
  static instances: FakeSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  binaryType = "arraybuffer";
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  sent: Uint8Array[] = [];

  constructor(public url: string) {
    FakeSocket.instances.push(this);
  }

  send(data: Uint8Array): void {
    this.sent.push(data);
  }

  close(): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.onclose?.();
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  receive(frame: Uint8Array): void {
    this.onmessage?.({ data: frame.buffer } as MessageEvent);
  }
}

function updateFrames(socket: FakeSocket): Uint8Array[] {
  return socket.sent.filter((frame) => {
    const decoded = decodeFrame(frame);
    return decoded.type === MESSAGE_SYNC && decodeSync(decoded.payload).subtype === SYNC_UPDATE;
  });
}

function makeProvider(doc: Y.Doc, errors: string[] = []): RoomProvider {
  return new RoomProvider(doc, {
    roomId: "room-1",
    token: "",
    user: { name: "Ada", color: "#2563eb" },
    onStatus: () => undefined,
    onPresence: () => undefined,
    onError: (message) => errors.push(message),
  });
}

describe("RoomProvider outbox", () => {
  beforeEach(() => {
    FakeSocket.instances = [];
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("window", { location: { protocol: "http:", hostname: "localhost" } });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("retains offline updates until acknowledged", () => {
    const doc = new Y.Doc();
    const provider = makeProvider(doc);
    provider.connect();
    const first = FakeSocket.instances[0];
    first.open();
    first.sent = [];
    first.close();
    const text = doc.getText("content");
    for (let index = 0; index < 150; index += 1) text.insert(0, "x");
    vi.advanceTimersByTime(2000);
    const second = FakeSocket.instances[1];
    second.open();
    second.receive(
      encodeControl({ type: "welcome", limits: { max_frame_bytes: 250000, max_frames_per_second: 120 } }),
    );
    vi.advanceTimersByTime(PUMP_MS * 20);
    expect(updateFrames(second).length).toBe(8);
    for (let index = 0; index < 150; index += 1) {
      second.receive(encodeControl({ type: "applied", seq: index + 1 }));
      vi.advanceTimersByTime(PUMP_MS);
    }
    expect(updateFrames(second).length).toBe(150);
    provider.destroy();
  });

  it("re-sends an in-flight update lost before acknowledgement", () => {
    const doc = new Y.Doc();
    const provider = makeProvider(doc);
    provider.connect();
    const first = FakeSocket.instances[0];
    first.open();
    first.receive(
      encodeControl({ type: "welcome", limits: { max_frame_bytes: 250000, max_frames_per_second: 120 } }),
    );
    vi.advanceTimersByTime(20);
    first.sent = [];
    doc.getText("content").insert(0, "lost update");
    vi.advanceTimersByTime(20);
    expect(updateFrames(first).length).toBe(1);
    first.close();
    vi.advanceTimersByTime(2000);
    const second = FakeSocket.instances[1];
    second.open();
    second.receive(
      encodeControl({ type: "welcome", limits: { max_frame_bytes: 250000, max_frames_per_second: 120 } }),
    );
    vi.advanceTimersByTime(20);
    expect(updateFrames(second).length).toBe(1);
    provider.destroy();
  });

  it("honours server-advertised frame limits from welcome", () => {
    const doc = new Y.Doc();
    const errors: string[] = [];
    const limits: { maxFrameBytes: number; maxFramesPerSecond: number }[] = [];
    const provider = new RoomProvider(doc, {
      roomId: "room-1",
      token: "",
      user: { name: "Ada", color: "#2563eb" },
      onStatus: () => undefined,
      onPresence: () => undefined,
      onError: (message) => errors.push(message),
      onLimits: (value) => limits.push(value),
    });
    provider.connect();
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.receive(
      encodeControl({
        type: "welcome",
        limits: { max_frame_bytes: 2048, max_frames_per_second: 2 },
      }),
    );
    expect(limits.at(-1)?.maxFrameBytes).toBe(2048);
    socket.sent = [];
    doc.getText("content").insert(0, "x".repeat(3000));
    vi.advanceTimersByTime(100);
    expect(updateFrames(socket).length).toBe(0);
    expect(errors.join(" ")).toContain("2048");
    provider.destroy();
  });

  it("waits for welcome and drops queued updates above the advertised limit", () => {
    const doc = new Y.Doc();
    const errors: string[] = [];
    let recovery = false;
    const provider = new RoomProvider(doc, {
      roomId: "room-1",
      token: "",
      user: { name: "Ada", color: "#2563eb" },
      onStatus: () => undefined,
      onPresence: () => undefined,
      onError: (message) => errors.push(message),
      onRecoveryRequired: () => {
        recovery = true;
      },
    });
    provider.connect();
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.sent = [];
    doc.getText("content").insert(0, "x".repeat(3000));
    vi.advanceTimersByTime(50);
    expect(updateFrames(socket).length).toBe(0);

    socket.receive(
      encodeControl({
        type: "welcome",
        limits: { max_frame_bytes: 2048, max_frames_per_second: 60 },
      }),
    );
    vi.advanceTimersByTime(50);
    expect(updateFrames(socket).length).toBe(0);
    expect(errors.join(" ")).toContain("frame limit");
    expect(recovery).toBe(true);
    provider.destroy();
  });

  it("sends a normal queued edit once limits arrive", () => {
    const doc = new Y.Doc();
    const provider = makeProvider(doc);
    provider.connect();
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.sent = [];
    doc.getText("content").insert(0, "small edit");
    vi.advanceTimersByTime(20);
    expect(updateFrames(socket).length).toBe(0);
    socket.receive(
      encodeControl({
        type: "welcome",
        limits: { max_frame_bytes: 2048, max_frames_per_second: 60 },
      }),
    );
    vi.advanceTimersByTime(30);
    expect(updateFrames(socket).length).toBe(1);
    provider.destroy();
  });

  it("requests recovery when a need_state resync exceeds the frame limit", () => {
    const doc = new Y.Doc();
    let recovery = false;
    const provider = new RoomProvider(doc, {
      roomId: "room-1",
      token: "",
      user: { name: "Ada", color: "#2563eb" },
      onStatus: () => undefined,
      onPresence: () => undefined,
      onRecoveryRequired: () => {
        recovery = true;
      },
    });
    provider.connect();
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.receive(
      encodeControl({ type: "welcome", limits: { max_frame_bytes: 2048, max_frames_per_second: 60 } }),
    );
    const large = new Y.Doc();
    large.getText("content").insert(0, "x".repeat(3000));
    Y.applyUpdate(doc, Y.encodeStateAsUpdate(large), "remote");
    socket.receive(encodeControl({ type: "need_state" }));
    expect(recovery).toBe(true);
    provider.destroy();
  });

  it("reports an explicit error for edits above the frame limit", () => {
    const doc = new Y.Doc();
    const errors: string[] = [];
    const provider = makeProvider(doc, errors);
    provider.connect();
    FakeSocket.instances[0].open();
    doc.getText("content").insert(0, "x".repeat(300000));
    expect(errors.join(" ")).toContain("at most");
    provider.destroy();
  });
});
