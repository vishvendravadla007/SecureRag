import { test, expect } from "@playwright/test";
import { apiLogin, collectDiagnostics, gotoAuthed } from "../helpers/session";

test.describe("Dashboard", () => {
  let diag: ReturnType<typeof collectDiagnostics>;

  test.beforeEach(async ({ page }) => {
    diag = collectDiagnostics(page);
    await gotoAuthed(page, "/app/dashboard");
    await page.waitForLoadState("networkidle", { timeout: 30_000 }).catch(() => undefined);
  });

  test("dashboard loads with greeting, stat cards, chart and quick actions", async ({ page }) => {
    await expect(page).toHaveURL(/\/app\/dashboard/);
    await expect(page.getByRole("alert", { name: /failed|error/i })).toHaveCount(0);

    // user greeting (any name)
    await expect(page.locator("h1, h2").filter({ hasText: /welcome|good (morning|afternoon|evening)|hello/i })).toBeVisible();

    // four stat cards
    for (const label of ["Documents", "Users", "AI queries", "Storage"]) {
      await expect(page.getByText(label, { exact: true }).first(), `stat card ${label}`).toBeVisible();
    }

    // quick action buttons
    await expect(page.getByRole("button", { name: "Upload documents" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask the assistant" })).toBeVisible();

    // security pills
    for (const pill of ["Organization isolated", "Secure connection"]) {
      await expect(page.getByText(pill).first()).toBeVisible();
    }
  });

  test("stat card numbers are rendered as numbers (no NaN/undefined)", async ({ page }) => {
    const body = await page.getByRole("main").innerText();
    expect(body, "no NaN leak").not.toContain("NaN");
    expect(body, "no undefined leak").not.toContain("undefined");
    expect(body, "no [object leak").not.toContain("[object");
  });

  test("query activity chart renders an SVG series", async ({ page }) => {
    const chart = page.locator("svg.recharts-surface").first();
    await expect(chart).toBeVisible();
    const lines = page.locator(".recharts-cartesian-line, .recharts-line, .recharts-area");
    expect(await lines.count()).toBeGreaterThan(0);
  });

  test("quick action 'Upload documents' navigates to /app/documents", async ({ page }) => {
    await page.getByRole("button", { name: "Upload documents" }).click();
    await expect(page).toHaveURL(/\/app\/documents/);
  });

  test("quick action 'Ask the assistant' navigates to /app/chat", async ({ page }) => {
    await page.getByRole("button", { name: "Ask the assistant" }).click();
    await expect(page).toHaveURL(/\/app\/chat/);
  });

  test("collections overview links through to filtered documents", async ({ page }) => {
    const collectionCard = page.locator('a[href^="/app/documents?collection="]').first();
    if (await collectionCard.count()) {
      const href = await collectionCard.getAttribute("href");
      await collectionCard.click();
      await expect(page).toHaveURL(new RegExp(`collection=${href?.split("collection=")[1] ?? ""}`));
    } else {
      test.info().annotations.push({ type: "note", description: "no collections on dashboard (empty state OK)" });
    }
  });

  test("dashboard API returns 200 and sane JSON shape", async ({ page }) => {
    const res = await page.request.get("http://localhost:8000/api/v1/analytics/dashboard", { failOnStatusCode: false });
    expect(res.status()).toBe(200);
    const json = await res.json();
    expect(typeof json).toBe("object");
    expect(json).not.toBeNull();
  });

  test.afterAll(async () => {
    const issues = [
      ...diag.consoleErrors.filter((e) => !/favicon|Download the React DevTools/i.test(e)),
      ...diag.pageErrors,
      ...diag.failedRequests.filter((r) => !/\/auth\/me/.test(r.url)),
    ];
    if (issues.length) {
      console.log("[dashboard diagnostics]", issues.slice(0, 20));
    }
  });
});
