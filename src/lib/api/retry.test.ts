import { describe, expect, it } from "vitest";
import { ApiError } from "./client";
import { queryRetryDelay, shouldRetryQuery } from "./retry";

describe("Dashboard & query retry resilience", () => {
  it("does not retry client 4xx ApiError responses", () => {
    expect(shouldRetryQuery(0, new ApiError("Unauthorized", 401))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError("Forbidden", 403))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError("Not found", 404))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError("Too many requests", 429))).toBe(false);
  });

  it("retries up to 3 times on Render cold-start network or 502/503/504 errors", () => {
    for (const status of [0, 502, 503, 504]) {
      const err = new ApiError("Gateway unavailable", status);
      expect(shouldRetryQuery(0, err)).toBe(true);
      expect(shouldRetryQuery(2, err)).toBe(true);
      expect(shouldRetryQuery(3, err)).toBe(false);
    }
  });

  it("caps retry backoff at 8 seconds", () => {
    expect(queryRetryDelay(0)).toBe(1500);
    expect(queryRetryDelay(1)).toBe(3000);
    expect(queryRetryDelay(2)).toBe(6000);
    expect(queryRetryDelay(5)).toBe(8000);
  });
});
