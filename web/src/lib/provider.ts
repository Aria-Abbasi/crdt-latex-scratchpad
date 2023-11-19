import * as Y from "yjs";

import {
  AwarenessState,
  MESSAGE_AWARENESS,
  MESSAGE_CONTROL,
  MESSAGE_SYNC,
  SYNC_STEP2,
  SYNC_UPDATE,
  decodeAwareness,
  decodeControl,
  decodeFrame,
  decodeSync,
  encodeAwareness,
  encodeControl,
  encodeSyncUpdate,
} from "./protocol";

export type ConnectionStatus = "connecting" | "online" | "offline";

const DEFAULT_MAX_FRAME_BYTES = 250_000;
const DEFAULT_FRAME_RATE = 120;
const FRAME_OVERHEAD = 32;

export interface PresenceUser {
  clientId: number;
  name: string;
  color: string;
  cursor?: { anchor: number; head: number } | null;
}

export interface ProviderLimits {
  maxFrameBytes: number;
  maxFramesPerSecond: number;
}

export interface ProviderOptions {
  roomId: string;
  token: string;
  user: { name: string; color: string };
  onStatus: (status: ConnectionStatus) => void;
  onPresence: (users: PresenceUser[]) => void;
  onError?: (message: string) => void;
  onLimits?: (limits: ProviderLimits) => void;
  onRecoveryRequired?: () => void;
}

interface PresenceRecord {
  clock: number;
  user: PresenceUser;
}

function websocketUrl(roomId: string, token: string): string {
  const configured = process.env.NEXT_PUBLIC_WS_URL;
  const base = configured && configured.length > 0
    ? configured.replace(/\/$/, "")
    : `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.hostname}:8000`;
  const params = new URLSearchParams();
  if (token) params.set("token", token);
  const query = params.toString();
  return `${base}/ws/rooms/${encodeURIComponent(roomId)}${query ? `?${query}` : ""}`;
}

/** Yjs relay client speaking the repository's binary protocol. */
export class RoomProvider {
  private readonly doc: Y.Doc;
  private readonly options: ProviderOptions;
  private socket: WebSocket | null = null;
  private destroyed = false;
  private fatal = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private awarenessTimer: ReturnType<typeof setInterval> | null = null;
  private clock = 0;
  private appliedSeq = 0;
  private outbox: Uint8Array[] = [];
  private inflight = 0;
  private pumpTimer: ReturnType<typeof setTimeout> | null = null;
  private maxFrameBytes = DEFAULT_MAX_FRAME_BYTES;
  private frameRate = DEFAULT_FRAME_RATE;
  private limitsKnown = false;
  private readonly presence = new Map<number, PresenceRecord>();
  private readonly clientId: number;
  private cursor: { anchor: number; head: number } | null = null;
  private readonly onDocUpdate: (update: Uint8Array, origin: unknown) => void;

  constructor(doc: Y.Doc, options: ProviderOptions) {
    this.doc = doc;
    this.options = options;
    this.clientId = doc.clientID;
    this.onDocUpdate = (update, origin) => {
      if (origin === this || origin === "remote") return;
      if (update.byteLength > this.maxFrameBytes - FRAME_OVERHEAD) {
        this.options.onError?.(
          `This edit is ${update.byteLength} bytes; the relay accepts at most ${this.maxFrameBytes}. Split large pastes into smaller edits.`,
        );
        this.options.onRecoveryRequired?.();
        return;
      }
      this.outbox.push(update);
      this.schedulePump(0);
    };
    this.doc.on("update", this.onDocUpdate);
  }

  connect(): void {
    if (this.destroyed) return;
    this.options.onStatus("connecting");
    const socket = new WebSocket(websocketUrl(this.options.roomId, this.options.token));
    socket.binaryType = "arraybuffer";
    this.socket = socket;

    socket.onopen = () => {
      if (this.destroyed) return;
      this.options.onStatus("online");
      this.presence.clear();
      this.options.onPresence([]);
      this.inflight = 0;
      this.limitsKnown = false;
      this.send(encodeControl({ type: "hello", protocol: 1, since: this.appliedSeq }));
      this.sendAwareness();
      if (this.awarenessTimer) clearInterval(this.awarenessTimer);
      this.awarenessTimer = setInterval(() => this.sendAwareness(), 5000);
    };

    socket.onmessage = (event: MessageEvent) => {
      if (!(event.data instanceof ArrayBuffer)) return;
      try {
        this.handleFrame(new Uint8Array(event.data));
      } catch (error) {
        this.options.onError?.(error instanceof Error ? error.message : "protocol error");
      }
    };

    socket.onclose = () => {
      if (this.awarenessTimer) {
        clearInterval(this.awarenessTimer);
        this.awarenessTimer = null;
      }
      if (this.pumpTimer) {
        clearTimeout(this.pumpTimer);
        this.pumpTimer = null;
      }
      this.inflight = 0;
      if (this.destroyed || this.fatal) return;
      this.options.onStatus("offline");
      this.scheduleReconnect();
    };

    socket.onerror = () => {
      this.options.onStatus("offline");
    };
  }

  private scheduleReconnect(): void {
    if (this.destroyed || this.fatal || this.reconnectTimer) return;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, 1500);
  }

  private handleFrame(data: Uint8Array): void {
    const { type, payload } = decodeFrame(data);
    if (type === MESSAGE_SYNC) {
      const { subtype, update } = decodeSync(payload);
      if ((subtype === SYNC_UPDATE || subtype === SYNC_STEP2) && update.length > 0) {
        Y.applyUpdate(this.doc, update, "remote");
      }
      return;
    }
    if (type === MESSAGE_AWARENESS) {
      this.mergePresence(decodeAwareness(payload));
      return;
    }
    if (type === MESSAGE_CONTROL) {
      const message = decodeControl(payload);
      if (message.type === "error") {
        const code = String(message.code ?? "");
        this.options.onError?.(String(message.message ?? code ?? "server error"));
        if (code === "frame_too_large") {
          if (this.outbox.length > 0) {
            this.outbox.shift();
            this.inflight = Math.max(0, this.inflight - 1);
          }
          this.options.onRecoveryRequired?.();
        }
        if (code === "unauthorized" || code === "invalid_room" || code === "room_full") {
          this.fatal = true;
          this.socket?.close();
        }
      }
      if (message.type === "applied") {
        if (this.inflight > 0) {
          this.outbox.shift();
          this.inflight -= 1;
        }
        this.schedulePump(0);
      }
      if (message.type === "welcome") {
        const limits = message.limits;
        if (limits !== null && typeof limits === "object") {
          const record = limits as Record<string, unknown>;
          if (typeof record.max_frame_bytes === "number") {
            this.maxFrameBytes = record.max_frame_bytes;
          }
          if (typeof record.max_frames_per_second === "number") {
            this.frameRate = record.max_frames_per_second;
          }
        }
        this.limitsKnown = true;
        const retained: Uint8Array[] = [];
        for (const update of this.outbox) {
          if (update.byteLength <= this.maxFrameBytes - FRAME_OVERHEAD) retained.push(update);
          else {
            this.options.onError?.(
              "A queued edit exceeds the server's frame limit. Clear the local cache to resync from the server.",
            );
            this.options.onRecoveryRequired?.();
          }
        }
        this.outbox = retained;
        this.inflight = 0;
        this.options.onLimits?.({
          maxFrameBytes: this.maxFrameBytes,
          maxFramesPerSecond: this.frameRate,
        });
        this.schedulePump(0);
      }
      if (message.type === "replay_done" && typeof message.seq === "number") {
        this.appliedSeq = message.seq;
      }
      if (message.type === "seq" && typeof message.seq === "number") {
        this.appliedSeq = Math.max(this.appliedSeq, message.seq);
      }
      if (message.type === "need_state") {
        const state = Y.encodeStateAsUpdate(this.doc);
        if (state.byteLength <= this.maxFrameBytes - FRAME_OVERHEAD) {
          this.send(encodeSyncUpdate(state));
        } else {
          this.options.onError?.("Document is too large to resynchronise in one frame.");
          this.options.onRecoveryRequired?.();
        }
      }
    }
  }

  private mergePresence(states: AwarenessState[]): void {
    for (const entry of states) {
      if (entry.state === null) {
        this.presence.delete(entry.clientId);
        continue;
      }
      const record = this.presence.get(entry.clientId);
      if (record && entry.clock < record.clock) continue;
      const user = entry.state.user;
      if (user === null || typeof user !== "object") continue;
      const fields = user as Record<string, unknown>;
      const name = typeof fields.name === "string" ? fields.name : "Anonymous";
      const color = typeof fields.color === "string" ? fields.color : "#64748b";
      let position: { anchor: number; head: number } | null = null;
      const cursor = entry.state.cursor;
      if (cursor !== null && typeof cursor === "object") {
        const c = cursor as Record<string, unknown>;
        if (typeof c.anchor === "number" && typeof c.head === "number") {
          position = { anchor: c.anchor, head: c.head };
        }
      }
      this.presence.set(entry.clientId, {
        clock: entry.clock,
        user: { clientId: entry.clientId, name, color, cursor: position },
      });
    }
    this.options.onPresence(
      [...this.presence.values()]
        .map((record) => record.user)
        .sort((left, right) => left.clientId - right.clientId),
    );
  }

  private schedulePump(delay: number): void {
    if (this.pumpTimer || this.destroyed || this.fatal || !this.limitsKnown) return;
    const maxInflight = Math.max(1, Math.min(8, Math.floor(this.frameRate / 10)));
    if (this.inflight >= maxInflight || this.outbox.length === 0) return;
    this.pumpTimer = setTimeout(() => {
      this.pumpTimer = null;
      if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;
      if (this.inflight >= maxInflight) return;
      const update = this.outbox[this.inflight];
      if (!update) return;
      this.send(encodeSyncUpdate(update));
      this.inflight += 1;
      this.schedulePump(Math.max(12, Math.ceil(1000 / Math.max(1, this.frameRate * 0.8))));
    }, delay);
  }

  private sendAwareness(): void {
    this.clock += 1;
    const state = {
      user: { name: this.options.user.name, color: this.options.user.color },
      cursor: this.cursor,
      clock: this.clock,
    };
    this.send(encodeAwareness([{ clientId: this.clientId, clock: this.clock, state }]));
  }

  setCursor(anchor: number, head: number): void {
    this.cursor = { anchor, head };
    this.sendAwareness();
  }

  private send(frame: Uint8Array): void {
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      this.socket.send(frame);
    }
  }

  destroy(): void {
    this.destroyed = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.awarenessTimer) clearInterval(this.awarenessTimer);
    this.doc.off("update", this.onDocUpdate);
    this.socket?.close();
    this.socket = null;
  }
}
