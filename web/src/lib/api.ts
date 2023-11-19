export interface Snapshot {
  version: number;
  update_count: number;
  seq_high: number;
  size_bytes: number;
  label: string | null;
  created_at: string;
}

export interface SnapshotList {
  items: Snapshot[];
  total: number;
  limit: number;
  offset: number;
  latest_version: number;
}

export interface RestoredSnapshot extends Snapshot {
  frames: number;
  payload_b64: string;
  restored_from: number;
}

const BASE = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

async function request<T>(path: string, init?: RequestInit, token = ""): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { "X-Room-Token": token } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    let detail = `request failed with status ${response.status}`;
    try {
      const payload: unknown = await response.json();
      if (payload && typeof payload === "object" && "detail" in payload) {
        detail = String((payload as { detail: unknown }).detail);
      }
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export function listSnapshots(roomId: string, token = "", limit = 20): Promise<SnapshotList> {
  return request<SnapshotList>(
    `/api/rooms/${encodeURIComponent(roomId)}/snapshots?limit=${limit}`,
    undefined,
    token,
  );
}

export function checkpoint(roomId: string, token = "", label?: string): Promise<{ created: boolean; snapshot: Snapshot }> {
  return request(
    `/api/rooms/${encodeURIComponent(roomId)}/snapshots`,
    { method: "POST", body: JSON.stringify({ label: label ?? null }) },
    token,
  );
}

export function restoreSnapshot(roomId: string, version: number, token = ""): Promise<RestoredSnapshot> {
  return request(
    `/api/rooms/${encodeURIComponent(roomId)}/snapshots/${version}/restore`,
    { method: "POST" },
    token,
  );
}

export function base64ToBytes(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}
