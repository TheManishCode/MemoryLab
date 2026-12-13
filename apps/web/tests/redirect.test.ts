import { describe, expect, it } from "vitest";
import { safeNext } from "@/lib/redirect";

describe("safeNext", () => {
  it("keeps a destination that is a path on this site", () => {
    for (const path of ["/runs", "/runs/abc-123", "/runs?tab=events", "/runs/abc#step-12", "/"]) {
      expect(safeNext(path)).toBe(path);
    }
  });

  it("falls back for anything that would leave the site", () => {
    for (const elsewhere of [
      "https://evil.example",
      "http://evil.example",
      "//evil.example",
      "/\\evil.example",
      "\\evil.example",
      "javascript:alert(1)",
      "evil.example",
      " /runs",
      "",
    ]) {
      expect(safeNext(elsewhere)).toBe("/runs");
    }
  });

  it("falls back for control characters that could split a header or a line", () => {
    for (const bad of ["/runs\r\nSet-Cookie: x=1", "/runs\nLocation: https://evil.example", "/runs\u0000", "/runs\u001f"]) {
      expect(safeNext(bad)).toBe("/runs");
    }
  });

  it("treats a missing destination as none and uses the caller's fallback", () => {
    expect(safeNext(null)).toBe("/runs");
    expect(safeNext(undefined)).toBe("/runs");
    expect(safeNext(null, "/login")).toBe("/login");
    expect(safeNext("//evil.example", "/login")).toBe("/login");
  });
});
