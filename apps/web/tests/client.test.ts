import { afterEach, describe, expect, it, vi } from "vitest";
import { api, session } from "@/lib/client";

const requests = [() => api("/runs"), () => session("login", {})];

afterEach(() => vi.restoreAllMocks());

function throttle(value: string | null) {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ code: "rate_limited" }), {
    status: 429,
    headers: value === null ? {} : { "retry-after": value },
  }));
}

describe.each(requests)("Retry-After handling", (request) => {
  it("uses delta seconds", async () => {
    throttle("15");
    await expect(request()).rejects.toMatchObject({ status: 429, retryAfter: 15 });
  });

  it("rounds up the remaining wait for an HTTP date", async () => {
    vi.spyOn(Date, "now").mockReturnValue(Date.UTC(2026, 0, 1, 0, 0, 0, 500));
    throttle(new Date(Date.UTC(2026, 0, 1, 0, 0, 15)).toUTCString());
    await expect(request()).rejects.toMatchObject({ retryAfter: 15 });
  });

  it.each([null, "0", "-5", "1.5", "Infinity", "not a date", "Sat, 31 Feb 2029 00:00:00 GMT", "Thu, 01 Jan 1970 00:00:00 GMT"])(
    "does not show a wait for %s", async (value) => {
      throttle(value);
      await expect(request()).rejects.toMatchObject({ retryAfter: null });
    },
  );
});
