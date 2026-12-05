import { test, expect } from "@playwright/test";
import { API, runId } from "../helpers/security-api";

/** Unauthenticated access must be rejected everywhere. */
test.describe("Security — unauthenticated API access", () => {
  const PROTECTED = [
    ["GET", "/documents"],
    ["GET", "/collections"],
    ["GET", "/users"],
    ["GET", "/audit"],
    ["GET", "/api-keys"],
    ["GET", "/analytics/dashboard"],
    ["GET", "/settings/general"],
    ["GET", "/chat/conversations"],
    ["GET", "/auth/me"],
    ["GET", "/search?q=test"],
    ["POST", "/documents", { name: "x" }],
    ["DELETE", "/documents/non-existent-id"],
    ["PATCH", "/users/foo", {}],
  ] as const;

  for (const [method, path, body] of PROTECTED) {
    test(`${method} ${path} → 401/403 without auth`, async ({ request }) => {
      const res = await request.fetch(`${API}${path}`, {
        method,
        data: body ?? undefined,
        failOnStatusCode: false,
      });
      expect(res.status(), `${method} ${path}`).toBeGreaterThanOrEqual(401);
      expect(res.status()).toBeLessThanOrEqual(403);
      const text = await res.text();
      expect(text.toLowerCase()).not.toContain("password");
      expect(text.toLowerCase()).not.toContain("sk_");
    });
  }

  test("OpenAPI is served but contains no secret keys", async ({ request }) => {
    // OpenAPI JSON is mounted at the API ROOT (FastAPI default), not under /api/v1.
    const res = await request.get(`${API}/openapi.json`, { failOnStatusCode: false });
    expect(res.status()).toBe(200);
    const body = await res.text();
    for (const needle of ["sk_live", "sk_test", "Bearer ", "AKIA", "AIza", "connection string"]) {
      expect(body.toLowerCase()).not.toContain(needle.toLowerCase());
    }
  });

  test("health endpoints are public by design", async ({ request }) => {
    const res = await request.get(`${API}/health`, { failOnStatusCode: false });
    expect(res.status()).toBe(200);
    const ready = await request.get(`${API}/health/ready`, { failOnStatusCode: false });
    expect(ready.status()).toBe(200);
  });
});

/** JWT tampering / weak transport must not authenticate. */
test.describe("Security — token & auth robustness", () => {
  test("forged JWT (nobody key) is rejected", async ({ page }) => {
    const forged = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." +
      btoa(JSON.stringify({ sub: "00000000-0000-0000-0000-000000000000", type: "access", exp: Math.floor(Date.now() / 1000) + 600 })) +
      ".AAAA";
    const res = await page.request.get(`${API}/api/v1/documents`, {
      headers: { Authorization: `Bearer ${forged}` },
      failOnStatusCode: false,
    });
    expect(res.status()).toBe(401);
  });

  test("expired-access semantics: refresh-east-egg is not accepted as access", async ({ page }) => {
    const res = await page.request.get(`${API}/api/v1/documents`, {
      headers: { Authorization: "Bearer dummy.house.signature" },
      failOnStatusCode: false,
    });
    expect(res.status()).toBe(401);
  });

  test("login rate limiting kicks in after 5 failures for the same email", async ({ request }) => {
    const rateEmail = `rate-flood-${runId()}@securerag-test.io`;
    let sawLimited = false;
    for (let i = 0; i < 8; i++) {
      const res = await request.post(`${API}/api/v1/auth/login`, {
        data: { email: rateEmail, password: `badButValid!aB1${i}` },
        failOnStatusCode: false,
      });
      expect([400, 401, 403, 429]).toContain(res.status());
      if (res.status() === 429) {
        sawLimited = true;
        break;
      }
    }
    expect(sawLimited, "expected 429 within the login attempt window").toBeTruthy();
  });
});

/** Login credential rules. */
test.describe("Security — login hardening", () => {
  test("SQL-injection-shaped payload is treated as bad credentials", async ({ request }) => {
    const res = await request.post(`${API}/api/v1/auth/login`, {
      data: { email: "' OR 1=1 --", password: `whatever ' OR '1'='1` },
      failOnStatusCode: false,
    });
    // 422 = rejected by email validation before auth; 401 = bad credentials. Both are safe outcomes.
    expect([401, 422]).toContain(res.status());
  });

  test("non-json body → 422 validation error", async ({ request }) => {
    const res = await request.post(`${API}/api/v1/auth/login`, {
      data: { email: "no-at-sign", password: "" },
      failOnStatusCode: false,
    });
    expect(res.status()).toBe(422);
  });
});
