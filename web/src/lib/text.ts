export interface Splice {
  index: number;
  removed: number;
  inserted: string;
}

/** Minimal single-splice diff used to mirror textarea edits into a Y.Text. */
export function singleSplice(before: string, after: string): Splice {
  if (before === after) return { index: 0, removed: 0, inserted: "" };
  const maxPrefix = Math.min(before.length, after.length);
  let start = 0;
  while (start < maxPrefix && before[start] === after[start]) start += 1;
  let endBefore = before.length;
  let endAfter = after.length;
  while (endBefore > start && endAfter > start && before[endBefore - 1] === after[endAfter - 1]) {
    endBefore -= 1;
    endAfter -= 1;
  }
  return {
    index: start,
    removed: endBefore - start,
    inserted: after.slice(start, endAfter),
  };
}

export function applySplice(target: { delete(index: number, length: number): void; insert(index: number, text: string): void }, splice: Splice): void {
  if (splice.removed > 0) target.delete(splice.index, splice.removed);
  if (splice.inserted.length > 0) target.insert(splice.index, splice.inserted);
}

export function byteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}

const FRAME_HEADROOM = 32;
const UPDATE_OVERHEAD = 64;
const REPLACEMENT_OVERHEAD = 48;
const DEFAULT_LIMIT = 200_000;

export function frameBudget(limit: number): number {
  return Math.max(0, limit - FRAME_HEADROOM);
}

export function resolveInitialLimit(stored: string | null): number {
  if (stored === null) return DEFAULT_LIMIT;
  const parsed = Number.parseInt(stored, 10);
  if (!Number.isFinite(parsed) || parsed < 1024 || parsed > 4_000_000) return DEFAULT_LIMIT;
  return parsed;
}

/** Conservative pre-apply check shared with the provider's backstop. */
export function exceedsByteLimit(value: string, limit: number, removed = 0): boolean {
  const replacementCost = removed > 0 ? REPLACEMENT_OVERHEAD : 0;
  return byteLength(value) + UPDATE_OVERHEAD + replacementCost > frameBudget(limit);
}

export function colorFor(name: string): string {
  const palette = ["#2563eb", "#db2777", "#059669", "#d97706", "#7c3aed", "#0891b2", "#dc2626"];
  let hash = 0;
  for (let index = 0; index < name.length; index += 1) {
    hash = (hash * 31 + name.charCodeAt(index)) % 100000;
  }
  return palette[hash % palette.length];
}
