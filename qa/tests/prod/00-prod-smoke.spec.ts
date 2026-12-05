import { test, expect } from "@playwright/test";
import fs from "fs";
import path from "path";
import { QA_EMAIL, QA_PASSWORD } from "../helpers/session";

/**
 * PRODUCTION SMOKE — READ-ONLY.
 *
 * Hard rules:
 *  * No account creation, no data mutation, no deletion of anything.
 *  * Only the designated test account may authenticate (QA_EMAIL/QA_PASSWORD),
 *    selected by the owner. UX checks that would mutate state are skipped.
 *  * No secrets are printed: credentials never appear in logs.
 */
const API = process.env.QA_API_URL ?? "https://securerag-3sxo.onrender.com";

let diagConsole: string[] = [];
let pageErrors: string[] = [];

test.beforeEach(async ({ page }) => {
  page.on("console", (m) => {
    if (m.type() === "error") diagConsole.push(m.text().slice(0, 300));
  });
  page.on("pageerror", (e) => pageErrors.push(String(e).slice(0, 300)));
});

test("production frontend serves login and app routes (unauthenticated redirects)", async ({ page }) => {
  await page.goto("/login", { waitUntil: "domcontentloaded", timeout: 90_000 });
  await expect(page.getByRole("button", { name: /^Sign in$/ })).toBeVisible({ timeout: 40_000 });

  // protected route must redirect when unauthenticated
  await page.goto("/app/dashboard", { waitUntil: "domcontentloaded", timeout: 90_000 });
  await page.waitForURL(/\/login/, { timeout: 60_000 });
  await expect(page).toHaveURL(/\/login/);
});

test("production backend health + openapi reachable, no secrets exposed", async ({ request }) => {
  const health = await request.get(`${API}/health`, { failOnStatusCode: false });
  expect(health.status()).toBe(200);
  const spec = await request.get(`${API}/openapi.json`, { failOnStatusCode: false });
  expect(spec.status()).toBe(200);
  const text = await spec.text();
  for (const needle of ["sk_live", "sk_test", "Bearer ", "postgresql", "postgres://", "postgres+"]) {
    expect(text.toLowerCase()).not.toContain(needle.toLowerCase());
  }
});

test("unauthenticated API rejects sensitive endpoints", async ({ request }) => {
  for (const path of ["/api/v1/documents", "/api/v1/users", "/api/v1/audit", "/api/v1/auth/me"]) {
    const res = await request.get(`${API}${path}`, { failOnStatusCode: false });
    expect([401, 403]).toContain(res.status());
  }
});

test("designated test account can authenticate (no data mutation)", async ({ page }) => {
  if (!process.env.QA_EMAIL || !process.env.QA_PASSWORD) {
    test.skip(true, "no designated production test account provided");
    return;
  }
  await page.goto("/login", { waitUntil: "domcontentloaded", timeout: 90_000 });
  await page.getByLabel("Work email").fill(QA_EMAIL);
  await page.getByLabel("Password", { exact: false }).fill(QA_PASSWORD);
  await page.getByRole("button", { name: /^Sign in$/ }).click();
  await page.waitForURL(/\/app\/dashboard/, { timeout: 90_000 }).catch(() => undefined);
  expect(page.url(), "login should land on dashboard").toContain("/app/dashboard");
});

test("dashboard renders with all nav present for the test account", async ({ page }) => {
  if (!process.env.QA_EMAIL || !process.env.QA_PASSWORD) {
    test.skip(true, "no designated production test account provided");
    return;
  }
  await page.goto("/login", { waitUntil: "domcontentloaded", timeout: 90_000 });
  await page.getByLabel("Work email").fill(QA_EMAIL);
  await page.getByLabel("Password", { exact: false }).fill(QA_PASSWORD);
  await page.getByRole("button", { name: /^Sign in$/ }).click();
  await page.waitForURL(/\/app\/dashboard/, { timeout: 90_000 });
  for (const label of ["Dashboard", "AI Chat", "Documents", "Collections", "Users", "Audit Logs", "API Keys", "Usage", "Settings"]) {
    await expect(page.locator(`a:has-text('${label}')`).first()).toBeVisible({ timeout: 30_000 });
  }
  const shotsDir = path.join(__dirname, "..", "..", "shots");
  fs.mkdirSync(shotsDir, { recursive: true });
  await page.screenshot({ path: path.join(shotsDir, "prod-dashboard.png"), fullPage: false });
});

test("production Google OAuth start endpoint behaves correctly", async ({ request }) => {
  const res = await request.get(`${API}/api/v1/auth/oauth/google`, {
    maxRedirects: 0,
    failOnStatusCode: false,
  });
  // 302 → Google, or 501 when OAuth not configured. Never a bare 500.
  expect([200, 302, 303, 501]).toContain(res.status());
});

test.afterAll(async () => {
  const filtered = diagConsole.filter((m) => !/favicon|shutdown|Install/i.test(m));
  if (filtered.length || pageErrors.length) {
    console.log(
      "[prod console/page errors]",
      JSON.stringify({ console: filtered.slice(0, 10), page: pageErrors.slice(0, 5) }, null, 2),
    );
  }
});
