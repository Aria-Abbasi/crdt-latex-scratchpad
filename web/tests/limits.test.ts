import { describe, expect, it } from "vitest";

import { byteLength, exceedsByteLimit, frameBudget, resolveInitialLimit } from "../src/lib/text";

describe("edit byte limits", () => {
  it("counts UTF-8 bytes, not characters", () => {
    expect(byteLength("abc")).toBe(3);
    expect(byteLength("é")).toBe(2);
    expect(byteLength("数学")).toBe(6);
  });

  it("uses a shared frame budget with update overhead", () => {
    expect(exceedsByteLimit("x".repeat(500), 2048)).toBe(false);
    expect(exceedsByteLimit("x".repeat(1995), 2048)).toBe(true);
    expect(frameBudget(2048)).toBe(2016);
  });

  it("accounts for deletion metadata in replacements", () => {
    expect(exceedsByteLimit("x".repeat(1900), 2048, 0)).toBe(false);
    expect(exceedsByteLimit("x".repeat(1910), 2048, 1910)).toBe(true);
  });

  it("restores a cached limit and falls back safely", () => {
    expect(resolveInitialLimit(null)).toBe(200_000);
    expect(resolveInitialLimit("2048")).toBe(2048);
    expect(resolveInitialLimit("garbage")).toBe(200_000);
    expect(resolveInitialLimit("10")).toBe(200_000);
  });

  it("still accepts normal edits at the minimum server limit", () => {
    expect(exceedsByteLimit("", 1024)).toBe(false);
    expect(exceedsByteLimit("x", 1024)).toBe(false);
    expect(exceedsByteLimit("x".repeat(100), 1024)).toBe(false);
    expect(exceedsByteLimit("x".repeat(500), 1024)).toBe(false);
    expect(exceedsByteLimit("x".repeat(1000), 1024)).toBe(true);
  });
});
