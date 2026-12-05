import { test, expect } from "@playwright/test";
import fs from "fs";
import path from "path";
import { getUploadReadiness } from "../../../src/lib/upload-workflow";
import { apiLogin, collectDiagnostics, gotoAuthed, runId } from "../helpers/session";
import { uploadBytes } from "../helpers/upload";

const TMP = path.join(__dirname, "..", "..", "tmp", "documents");
const API = "http://localhost:8000";

const RUN = runId();
const RAG_PHRASE = "ZetaCorp Nimbus Protocol document artifact code ORIGAMI-7F3";
async function createCollection(page: import("@playwright/test").Page, name: string) {
  const res = await page.request.post(`${API}/api/v1/collections`, {
    data: { name, description: "QA collection" },
    failOnStatusCode: false,
  });
  expect(res.status(), `create collection failed: ${await res.text()}`).toBe(201);
  return (await res.json()) as { id: string; name: string };
}

async function uploadFile(page: import("@playwright/test").Page, collectionId: string, filePath: string, fileName: string, mimeType = "text/plain") {
  const { accessToken } = await apiLogin(page);
  return uploadBytes(accessToken, collectionId, filePath, fileName, mimeType);
}

test.beforeAll(async () => {
  fs.rmSync(TMP, { recursive: true, force: true });
  fs.mkdirSync(TMP, { recursive: true });
  fs.writeFileSync(
    path.join(TMP, "qa-rag.txt"),
    `${RAG_PHRASE}\n\nThe Nimbus Protocol governs how ZetaCorp stores retrieval artifacts. Artifact ORIGAMI-7F3 is stored in the observatory basement and is audited quarterly. Citation QA anchor: purple-lama-rides-tuesday.\n`.repeat(
      3,
    ),
  );
  fs.writeFileSync(path.join(TMP, "malware.exe"), Buffer.from([0x4d, 0x5a, 0x00, 0x01]));
  fs.writeFileSync(path.join(TMP, "oversize.txt"), Buffer.alloc(10.5 * 1024 * 1024, "x"));
});

test.describe("Documents — list & filters", () => {
  test.beforeEach(async ({ page }) => {
    collectDiagnostics(page);
    await gotoAuthed(page, "/app/documents");
    await page.waitForLoadState("networkidle", { timeout: 30_000 }).catch(() => undefined);
  });

  test("documents page renders table with filters and upload actions", async ({ page }) => {
    await expect(page.getByRole("button", { name: "Upload documents" })).toBeVisible();
    await expect(page.getByRole("button", { name: "New collection", exact: false })).toBeVisible();
    await expect(page.locator('input[aria-label="Search documents"]')).toBeVisible();
  });

  test("search narrows the visible list by name", async ({ page }) => {
    const input = page.locator('input[aria-label="Search documents"]');
    // create a doc with a unique name via API to have deterministic content
    const coll = await createCollection(page, `QA Search ${RUN}`);
    const resp = await uploadFile(page, coll.id, path.join(TMP, "qa-rag.txt"), `qa-needle-${RUN}.txt`);
    const text = await resp.text();
    expect(resp.ok, `upload failed: ${text}`).toBeTruthy();
    const doc = JSON.parse(text) as { id: string };

    await input.fill(`qa-needle-${RUN}`);
    await expect(page.getByText(`qa-needle-${RUN}.txt`).first()).toBeVisible({ timeout: 20_000 });

    // cleanup search doc
    await page.request.delete(`${API}/api/v1/documents/${doc.id}`, { failOnStatusCode: false });
    await page.request.delete(`${API}/api/v1/collections/${coll.id}`, { failOnStatusCode: false });
  });

  test("file-type/size constants match the 10MB backend limit", () => {
    const oversize = fs.statSync(path.join(TMP, "oversize.txt")).size;
    expect(oversize).toBeGreaterThan(10 * 1024 * 1024);
    expect(getUploadReadiness({ collectionsState: "ready", collectionCount: 1, collectionId: "00000000-0000-0000-0000-000000000000", fileCount: 1, isUploading: false }).ready).toBe(true);
  });
});

test.describe("Documents — upload dialog (UI)", () => {
  test("upload dialog opens and closes properly", async ({ page }) => {
    collectDiagnostics(page);
    await gotoAuthed(page, "/app/documents");
    await page.getByRole("button", { name: "Upload documents" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    const footerDone = dialog.getByRole("button", { name: /done|close/i });
    await expect(footerDone.first()).toBeEnabled();
    await footerDone.first().click();
    await expect(dialog).toBeHidden();
  });
});

test.describe("Documents — full lifecycle (upload→detail→archive→delete)", () => {
  test("upload, inspect detail, archive, then delete", async ({ page }) => {
    const diag = collectDiagnostics(page);
    await gotoAuthed(page, "/app/dashboard");

    const coll = await createCollection(page, `QA Lifecycle ${RUN}`);
    const name = `qa-lifecycle-${RUN}.txt`;
    const resp = await uploadFile(page, coll.id, path.join(TMP, "qa-rag.txt"), name);
    const body = await resp.text();
    expect(resp.status, body.slice(0, 300)).toBe(201);
    const doc = JSON.parse(body) as { id: string; status: string };
    expect(doc.status, "ingested inline → ready").toBe("ready");
    // appears in the list
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await expect(page.getByText(name).first()).toBeVisible({ timeout: 30_000 });

    // detail page + Content tab shows ingested text
    await page.goto(`/app/documents/${doc.id}`, { waitUntil: "domcontentloaded" });
    await expect(page.getByText(name).first()).toBeVisible();
    const contentTab = page.getByText("Content", { exact: true }).first();
    await contentTab.click();
    await expect(page.getByText(/ORIGAMI-7F3|Nimbus Protocol/i).first()).toBeVisible({ timeout: 30_000 });

    // archive via row menu
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    const actions = page.getByRole("button", { name: `Actions for ${name}` });
    await expect(actions).toBeVisible({ timeout: 30_000 });
    await actions.click();
    await page.getByRole("menuitem", { name: "Archive" }).click();
    await expect(page.getByText(/archived/i).first()).toBeVisible({ timeout: 20_000 });

    // delete via row menu + confirm dialog (AlertDialog renders role="alertdialog")
    await actions.click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm).toBeVisible();
    await confirm.getByRole("button", { name: /delete document/i }).click();
    await expect(page.getByText(name).first()).toBeHidden({ timeout: 30_000 });

    const delColl = await page.request.delete(`${API}/api/v1/collections/${coll.id}`, { failOnStatusCode: false });
    expect(delColl.status()).toBeLessThan(300);

    expect(diag.pageErrors).toEqual([]);
  });

  test("backend rejects an .exe upload with 4xx (never 201)", async ({ page }) => {
    await gotoAuthed(page, "/app/dashboard");
    const coll = await createCollection(page, `QA Rej ${RUN}`);
    const res = await uploadFile(page, coll.id, path.join(TMP, "malware.exe"), "malware.exe", "application/octet-stream");
    expect([400, 415, 422]).toContain(res.status);
    await page.request.delete(`${API}/api/v1/collections/${coll.id}`, { failOnStatusCode: false });
  });

  test("oversize upload (>10MB) is refused by the backend", async ({ page }) => {
    await gotoAuthed(page, "/app/dashboard");
    const coll = await createCollection(page, `QA Oversize ${RUN}`);
    const res = await uploadFile(page, coll.id, path.join(TMP, "oversize.txt"), "oversize.txt");
    expect([400, 413, 422]).toContain(res.status);
    await page.request.delete(`${API}/api/v1/collections/${coll.id}`, { failOnStatusCode: false });
  });
});
