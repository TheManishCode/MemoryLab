import { describe, expect, it } from "vitest";
import { objectOrigin, productionProblems } from "@/lib/env";

describe("the bucket origin in front of presigned URLs", () => {
  it("is absent when no store origin is configured (a local directory)", () => {
    expect(objectOrigin(undefined)).toBeUndefined();
    expect(objectOrigin("")).toBeUndefined();
  });
  it("is reduced to an origin, because the CSP matches origins", () => {
    expect(objectOrigin("https://frames.example.net/some/bucket/key.png?sig=1")).toBe("https://frames.example.net");
    expect(objectOrigin("http://127.0.0.1:9000")).toBe("http://127.0.0.1:9000");
  });
  it("refuses a value that is not an http(s) URL at start rather than leaving frames blocked", () => {
    expect(() => objectOrigin("frames.example.net")).toThrow(/not a URL/);
    expect(() => objectOrigin("ftp://frames.example.net")).toThrow(/http\(s\)/);
  });
  it("must be https in production, like every other browser-facing URL", () => {
    const ok = { apiUrl: "https://api.example.org", authUrl: "https://auth.example.org", publicApiUrl: "https://api.example.org", siteUrl: "https://lab.example.org" };
    expect(productionProblems(ok)).toEqual([]);
    expect(productionProblems({ ...ok, objectOrigin: "https://frames.example.net" })).toEqual([]);
    expect(productionProblems({ ...ok, objectOrigin: "http://frames.example.net" })).toHaveLength(1);
    expect(productionProblems({ ...ok, objectOrigin: "http://127.0.0.1:9000" })).toEqual([]);
  });
});
