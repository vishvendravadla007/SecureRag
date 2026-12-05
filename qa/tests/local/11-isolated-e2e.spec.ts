import fs from "fs";
import path from "path";
import { test, expect, type Page, type Request } from "@playwright/test";

/**
 * Isolated browser E2E — real backend (isolated Postgres + Qdrant + Ollama),
 * real UI. Covers the fixes from this session end-to-end:
 *
 *  - login UI and session persistence across reload
 *  - in-memory Bearer token sent alongside the HttpOnly cookie
 *  - tenant hint is the real organization, never the old "org_acme" default
 *  - collection + TXT/PDF/table-only DOCX upload through the UI
 *  - download through the UI with byte-identical content
 *  - logout/login and data persistence
 *  - chat question answered with citations in the UI (real model)
 */

const API = process.env.QA_API_URL ?? "http://localhost:8000";
const RUN = process.env.QA_E2E_RUN ?? `browser-${Date.now().toString(36)}`;
const EMAIL = `qa.browser.${RUN}@example.com`;
const PASSWORD = "QaBrowser!2026Secure";
const FIXTURES = path.join(__dirname, "..", "..", "tmp", "e2e-isolated");

type Captured = { url: string; method: string; headers: Record<string, string> };

function capture(page: Page): Captured[] {
  const calls: Captured[] = [];
  page.on("request", (request: Request) => {
    if (request.url().startsWith(API)) {
      calls.push({
        url: request.url(),
        method: request.method(),
        headers: request.headers(),
      });
    }
  });
  return calls;
}

async function uiLogin(page: Page, email: string, password: string) {
  await page.goto("/login", { waitUntil: "domcontentloaded" });
  await page.getByLabel("Work email").fill(email);
  await page.getByRole("textbox", { name: "Password", exact: true }).fill(password);
  await page.getByRole("button", { name: /^Sign in$/ }).click();
  await page.waitForURL(/\/app\/dashboard/, { timeout: 60_000 });
}

test.describe("isolated browser E2E", () => {
  test.describe.configure({ mode: "serial" });

  let orgId = "";
  let collectionName = "";

  test.beforeAll(async ({ request }) => {
    const signup = await request.post(`${API}/auth/signup`, {
      data: {
        name: "Browser E2E Owner",
        email: EMAIL,
        password: PASSWORD,
        organizationName: `Browser E2E ${RUN}`,
      },
    });
    if (signup.status() === 201) {
      const session = (await signup.json()) as { user: { organizationId: string } };
      orgId = session.user.organizationId;
    } else {
      // Rerun against the same QA_E2E_RUN: reuse the existing account.
      const login = await request.post(`${API}/auth/login`, {
        data: { email: EMAIL, password: PASSWORD, remember: true },
      });
      expect(login.status(), await login.text()).toBe(200);
      const session = (await login.json()) as { user: { organizationId: string } };
      orgId = session.user.organizationId;
    }
    collectionName = `Browser Controls ${RUN}`;
  });

  test("login UI, real tenant hint and Bearer on live requests", async ({ page, context }) => {
    await context.clearCookies();
    const calls = capture(page);
    await uiLogin(page, EMAIL, PASSWORD);

    await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });

    const tenantCalls = calls.filter((call) => call.headers["x-tenant-id"]);
    expect(tenantCalls.length, "tenant hint header must be sent after login").toBeGreaterThan(0);
    for (const call of tenantCalls) {
      expect(call.headers["x-tenant-id"], `stale hint on ${call.url}`).toBe(orgId);
    }
    expect(tenantCalls.some((call) => call.headers["x-tenant-id"] === "org_acme")).toBe(false);

    const authedCalls = calls.filter((call) => call.headers.authorization);
    expect(authedCalls.length, "Bearer token must be attached to API calls").toBeGreaterThan(0);
    for (const call of authedCalls) {
      expect(call.headers.authorization).toMatch(/^Bearer .+/);
    }
    expect(
      authedCalls.some((call) => /\/auth\/me$/.test(call.url) === false),
      "non-auth API calls must carry the Bearer token",
    ).toBe(true);
  });

  test("create a collection through the UI", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "New collection", exact: false }).click();
    await page.getByLabel("Name").fill(collectionName);
    await page.getByRole("button", { name: "Create collection" }).click();
    await expect(page.getByRole("dialog")).toBeHidden({ timeout: 30_000 });
  });

  test("upload TXT, PDF and table-only DOCX through the UI", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "Upload documents" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();

    await dialog.getByRole("combobox", { name: "Destination collection" }).click();
    await page.getByRole("option", { name: collectionName }).click();

    await dialog.locator('input[type="file"]').setInputFiles([
      path.join(FIXTURES, "policy.txt"),
      path.join(FIXTURES, "incident.pdf"),
      path.join(FIXTURES, "controls.docx"),
    ]);
    await dialog.getByRole("button", { name: /^Upload 3 files$/ }).click();

    await expect(dialog.getByText("Stored, indexed and ready to search.")).toHaveCount(3, {
      timeout: 120_000,
    });
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(dialog).toBeHidden();

    for (const name of ["policy.txt", "incident.pdf", "controls.docx"]) {
      await expect(page.getByText(name).first()).toBeVisible({ timeout: 30_000 });
    }
  });

  test("download through the UI returns the exact bytes", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "Actions for policy.txt" }).click();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("menuitem", { name: "Download" }).click(),
    ]);
    const saved = await download.path();
    const bytes = fs.readFileSync(saved);
    expect(bytes.equals(fs.readFileSync(path.join(FIXTURES, "policy.txt")))).toBe(true);
  });

  test("reload keeps the session and rehydrates the Bearer token", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    const calls = capture(page);
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page).toHaveURL(/\/app\/dashboard/);
    await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await expect(page.getByText("policy.txt").first()).toBeVisible({ timeout: 30_000 });

    const documentCalls = calls.filter((call) => call.url.includes("/documents"));
    expect(documentCalls.length).toBeGreaterThan(0);
    expect(
      documentCalls.some((call) => (call.headers.authorization ?? "").startsWith("Bearer ")),
      "documents request after reload must use the rehydrated Bearer token",
    ).toBe(true);
  });

  test("logout then login keeps the documents", async ({ page, context }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.getByRole("button", { name: "Log out" }).first().click();
    await page.waitForURL(/\/login/, { timeout: 30_000 });
    await expect(page).toHaveURL(/\/login/);

    const cookies = await context.cookies();
    expect(cookies.filter((cookie) => cookie.name.startsWith("sr_")).length).toBe(0);

    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    for (const name of ["policy.txt", "incident.pdf", "controls.docx"]) {
      await expect(page.getByText(name).first()).toBeVisible({ timeout: 30_000 });
    }
  });

  test("chat answers with citations in the UI (real model)", async ({ page }) => {
    test.setTimeout(360_000);
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/chat", { waitUntil: "domcontentloaded" });
    const composer = page.locator('textarea[aria-label="Message"]');
    await expect(composer).toBeVisible({ timeout: 30_000 });
    await composer.fill("How often is the access review performed?");
    await composer.press("Enter");

    await expect(page.getByText("How often is the access review performed?").first()).toBeVisible({
      timeout: 30_000,
    });
    const main = page.locator("main");
    await expect(main.getByText(/quarter/i).first()).toBeVisible({ timeout: 300_000 });
    await expect(main.getByText("Sources", { exact: false }).first()).toBeVisible({
      timeout: 30_000,
    });
  });
});
