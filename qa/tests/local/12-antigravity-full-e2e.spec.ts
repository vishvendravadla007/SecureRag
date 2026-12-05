import fs from "fs";
import path from "path";
import { test, expect } from "@playwright/test";

const API = process.env.QA_API_URL ?? "http://localhost:8000";
const RUN = process.env.QA_E2E_RUN ?? `agy-${Date.now().toString(36)}`;
const EMAIL = `qa.agy.${RUN}@example.com`;
const PASSWORD = "QaAgy!2026Secure";
const NEW_PASSWORD = "QaAgy!2026Rotated";
const FIXTURES = path.join(__dirname, "..", "..", "tmp", "e2e-isolated");

async function uiLogin(page: import("@playwright/test").Page, email: string, password: string) {
  await page.goto("/login", { waitUntil: "domcontentloaded" });
  await page.getByLabel("Work email").fill(email);
  await page.getByRole("textbox", { name: "Password", exact: true }).fill(password);
  await page.getByRole("button", { name: /^Sign in$/ }).click();
  await page.waitForURL(/\/app\/dashboard/, { timeout: 60_000 });
  await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });
}

test.describe("Antigravity Full Isolated E2E", () => {
  test.describe.configure({ mode: "serial" });

  const collectionA = `Agy Policies ${RUN}`;
  const collectionB = `Agy Renamed ${RUN}`;
  const collectionScope = `Agy Focused ${RUN}`;

  test("signup via UI and verify live dashboard without demo text", async ({ page }) => {
    await page.goto("/signup", { waitUntil: "domcontentloaded" });
    await page.getByLabel("Full name").fill("Agy Test Owner");
    await page.getByLabel("Work email").fill(EMAIL);
    await page.getByLabel("Organization name").fill(`Agy Org ${RUN}`);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Confirm password", { exact: true }).fill(PASSWORD);
    await page.getByRole("checkbox").click();
    await page.getByRole("button", { name: /Create account/i }).click();
    await page.waitForURL(/\/app\/dashboard/, { timeout: 60_000 });
    await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });

    await expect(page.getByText("Total documents").first()).toBeVisible();
    await expect(page.getByText("Processed documents").first()).toBeVisible();
    await expect(page.getByText("Failed documents").first()).toBeVisible();
    await expect(page.getByText("Total collections").first()).toBeVisible();
    await expect(page.getByText("Demo dataset")).toHaveCount(0);
  });

  test("collections create, search, inspect, rename, and delete", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/collections", { waitUntil: "domcontentloaded" });

    // Create primary collection
    await page.getByRole("button", { name: /New collection/i }).click();
    let dialog = page.getByRole("dialog");
    await dialog.locator("#collection-name").fill(collectionA);
    await dialog.locator("#collection-description").fill("Primary policies");
    await dialog.getByRole("button", { name: /Create collection/i }).click();
    await expect(dialog).toBeHidden({ timeout: 20_000 });
    await expect(page.getByText(collectionA).first()).toBeVisible();

    // Create secondary collection and rename + delete it
    const tempName = `Temp Col ${RUN}`;
    await page.getByRole("button", { name: /New collection/i }).click();
    dialog = page.getByRole("dialog");
    await dialog.locator("#collection-name").fill(tempName);
    await dialog.getByRole("button", { name: /Create collection/i }).click();
    await expect(dialog).toBeHidden({ timeout: 20_000 });

    await page.getByRole("button", { name: `Actions for ${tempName}` }).click();
    await page.getByRole("menuitem", { name: /Rename \/ edit/i }).click();
    const editDialog = page.getByRole("dialog");
    await editDialog.locator("#edit-collection-name").fill(collectionB);
    await editDialog.getByRole("button", { name: /Save changes/i }).click();
    await expect(editDialog).toBeHidden({ timeout: 20_000 });
    await expect(page.getByText(collectionB).first()).toBeVisible();

    // Search filters to renamed collection
    await page.getByLabel("Search collections").fill(collectionB);
    await expect(page.getByText(collectionB).first()).toBeVisible();
    await expect(page.getByText(collectionA)).toHaveCount(0);
    await page.getByLabel("Search collections").fill("");

    // Delete secondary collection
    await page.getByRole("button", { name: `Actions for ${collectionB}` }).click();
    await page.getByRole("menuitem", { name: /Delete collection/i }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: /Delete collection/i }).click();
    await expect(page.getByText(collectionB)).toHaveCount(0, { timeout: 20_000 });

    // Create dedicated focused collection for single-doc RAG scope test
    await page.getByRole("button", { name: /New collection/i }).click();
    dialog = page.getByRole("dialog");
    await dialog.locator("#collection-name").fill(collectionScope);
    await dialog.getByRole("button", { name: /Create collection/i }).click();
    await expect(dialog).toBeHidden({ timeout: 20_000 });
    await expect(page.getByText(collectionScope).first()).toBeVisible();
  });

  test("upload TXT/PDF/DOCX, download exact bytes, and inspect activity", async ({ page }) => {
    await uiLogin(page, EMAIL, PASSWORD);
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });

    await page.getByRole("button", { name: /Upload documents/i }).first().click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("combobox", { name: "Destination collection" }).click();
    await page.getByRole("option", { name: collectionA }).click();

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

    // Download exact bytes
    await page.getByRole("button", { name: "Actions for policy.txt" }).click();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("menuitem", { name: "Download" }).click(),
    ]);
    const saved = await download.path();
    expect(fs.readFileSync(saved!).equals(fs.readFileSync(path.join(FIXTURES, "policy.txt")))).toBe(
      true,
    );

    // Document details + Activity tab
    await page.getByText("policy.txt").first().click();
    await page.waitForURL(/\/app\/documents\//, { timeout: 20_000 });
    await page.getByRole("tab", { name: "Activity" }).click();
    await expect(page.getByText(/Uploaded and queued for indexing/i).first()).toBeVisible({
      timeout: 15_000,
    });
  });

  test("AI chat grounded RAG answer with citations (real Ollama qwen3:4b)", async ({ page }) => {
    test.setTimeout(360_000);
    await uiLogin(page, EMAIL, PASSWORD);

    // Move policy.txt into focused collection so Qdrant collection-scoped retrieval is verified
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "Actions for policy.txt" }).click();
    await page.getByRole("menuitem", { name: "Move to collection" }).click();
    const moveDialog = page.getByRole("dialog");
    await moveDialog.getByRole("combobox", { name: "Destination collection" }).click();
    await page.getByRole("option", { name: collectionScope }).click();
    await moveDialog.getByRole("button", { name: "Move document" }).click();
    await expect(moveDialog).toBeHidden({ timeout: 20_000 });

    await page.goto("/app/chat", { waitUntil: "domcontentloaded" });
    await page.getByRole("combobox", { name: "Filter by collection" }).click();
    await page.getByRole("option", { name: collectionScope }).click();

    const composer = page.locator('textarea[aria-label="Message"]');
    await expect(composer).toBeVisible({ timeout: 30_000 });
    await composer.fill("How often is the access review performed?");
    await composer.press("Enter");

    const main = page.locator("main");
    await expect(main.getByText(/quarter/i).first()).toBeVisible({ timeout: 300_000 });
    await expect(main.getByText("Sources", { exact: false }).first()).toBeVisible({
      timeout: 30_000,
    });
    await main.getByRole("button", { name: "Helpful" }).first().click();
  });

  test("API key create, rotate, and revoke + API docs + notifications + profile", async ({
    page,
  }) => {
    await uiLogin(page, EMAIL, PASSWORD);

    // API Keys create -> rotate -> revoke
    await page.goto("/app/api-keys", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: /Create API Key/i }).click();
    const createDialog = page.getByRole("dialog");
    await createDialog.locator("#key-name").fill(`Agy Key ${RUN}`);
    await createDialog.getByRole("button", { name: /Create key/i }).click();
    const firstKey = await createDialog.locator("code").first().innerText();
    expect(firstKey).toMatch(/^sk_(live|test)_/);
    await createDialog.getByRole("button", { name: /Done/i }).click();

    await page.getByRole("button", { name: `Actions for Agy Key ${RUN}` }).click();
    await page.getByRole("menuitem", { name: /Rotate key/i }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: /Rotate key/i }).click();
    const rotDialog = page.getByRole("dialog");
    await expect(rotDialog.getByText(/Rotated API key/i)).toBeVisible({ timeout: 15_000 });
    const secondKey = await rotDialog.locator("code").first().innerText();
    expect(secondKey).toMatch(/^sk_(live|test)_/);
    expect(secondKey).not.toBe(firstKey);
    await rotDialog.getByRole("button", { name: /Done/i }).click();

    await page.getByRole("button", { name: `Actions for Agy Key ${RUN}` }).click();
    await page.getByRole("menuitem", { name: /Revoke key/i }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: /Revoke key/i }).click();
    await expect(page.getByText(`Agy Key ${RUN}`)).toHaveCount(0, { timeout: 15_000 });

    // API Docs page
    await page.goto("/app/api-docs", { waitUntil: "domcontentloaded" });
    await expect(page.getByText("/api/v1/search/retrieve").first()).toBeVisible();

    // Notifications bell uses real events
    await page.getByRole("button", { name: "Notifications" }).click();
    await expect(page.getByText("Elena Petrova")).toHaveCount(0);
    await expect(page.getByText(/API key/i).first()).toBeVisible({ timeout: 10_000 });

    // Profile settings update + password change
    await page.goto("/app/settings/profile", { waitUntil: "domcontentloaded" });
    await page.getByLabel("Full name").fill("Agy Updated Owner");
    await page.getByRole("button", { name: /Save changes/i }).click();
    await expect(page.getByText("Agy Updated Owner").first()).toBeVisible({ timeout: 10_000 });

    await page.getByLabel("Current password").fill(PASSWORD);
    await page.getByLabel("New password", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Confirm new password").fill(NEW_PASSWORD);
    await page.getByRole("button", { name: /Update password/i }).click();
    await expect(page.getByText(/Password updated/i)).toBeVisible({ timeout: 15_000 });
    void API;
  });
});
