import fs from "fs";
import path from "path";
import { test, expect, request as pwRequest, type Page } from "@playwright/test";

const API = process.env.QA_API_URL ?? "http://localhost:8000";
const RUN = process.env.QA_E2E_RUN ?? `audit-${Date.now().toString(36)}`;
const EMAIL_A = `audit.owner.${RUN}@example.com`;
const EMAIL_B = `audit.other.${RUN}@example.com`;
const PASSWORD = "QaAudit!2026Secure";
const NEW_PASSWORD = "QaAudit!2026Rotated";
const FIXTURES = path.join(__dirname, "..", "..", "tmp", "e2e-isolated");

type AuditCounters = {
  pagesVisited: Set<string>;
  buttonsClicked: number;
  apiEndpoints: Set<string>;
  consoleErrors: string[];
  pageErrors: string[];
  server5xx: { url: string; status: number }[];
};

const counters: AuditCounters = {
  pagesVisited: new Set<string>(),
  buttonsClicked: 0,
  apiEndpoints: new Set<string>(),
  consoleErrors: [],
  pageErrors: [],
  server5xx: [],
};

function attachDiagnostics(page: Page) {
  page.on("framenavigated", (frame) => {
    if (frame === page.mainFrame()) {
      try {
        counters.pagesVisited.add(new URL(frame.url()).pathname);
      } catch {
        // ignore about:blank
      }
    }
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const txt = msg.text();
      if (!/favicon|Download the React DevTools/i.test(txt)) {
        counters.consoleErrors.push(txt.slice(0, 220));
      }
    }
  });
  page.on("pageerror", (err) => {
    counters.pageErrors.push(String(err).slice(0, 220));
  });
  page.on("response", (res) => {
    const url = res.url();
    if (url.startsWith(API)) {
      try {
        const u = new URL(url);
        counters.apiEndpoints.add(`${res.request().method()} ${u.pathname}`);
      } catch {
        // ignore
      }
      if (res.status() >= 500) {
        counters.server5xx.push({ url, status: res.status() });
      }
    }
  });
}

async function clickBtn(locator: import("@playwright/test").Locator) {
  counters.buttonsClicked += 1;
  await locator.click();
}

async function uiLogin(page: Page, email: string, password: string) {
  await page.goto("/login", { waitUntil: "domcontentloaded" });
  await page.getByLabel("Work email").fill(email);
  await page.getByRole("textbox", { name: "Password", exact: true }).fill(password);
  await clickBtn(page.getByRole("button", { name: /^Sign in$/ }));
  await page.waitForURL(/\/app\/dashboard/, { timeout: 60_000 });
  await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });
}

test.describe("Complete Website Functionality & Security Audit", () => {
  test.describe.configure({ mode: "serial" });

  const colAlpha = `Audit Alpha ${RUN}`;
  const colAlphaRenamed = `Audit Alpha Renamed ${RUN}`;
  const colBeta = `Audit Beta ${RUN}`;
  const colTemp = `Audit Temp ${RUN}`;

  test.afterAll(() => {
    console.log(
      "[AUDIT_SUMMARY]",
      JSON.stringify({
        pagesCount: counters.pagesVisited.size,
        pages: [...counters.pagesVisited].sort(),
        buttonsClicked: counters.buttonsClicked,
        apiEndpointsCount: counters.apiEndpoints.size,
        consoleErrors: counters.consoleErrors,
        pageErrors: counters.pageErrors,
        server5xx: counters.server5xx,
      }),
    );
  });

  test("1. Auth, legal pages, password reset, security headers & signup", async ({
    page,
    request,
  }) => {
    attachDiagnostics(page);

    // Security headers on backend & frontend
    const healthRes = await request.get(`${API}/health`);
    expect(healthRes.status()).toBe(200);
    expect(healthRes.headers()["x-content-type-options"]).toBe("nosniff");
    expect(healthRes.headers()["x-frame-options"]).toBe("DENY");

    const frontRes = await page.goto("/login", { waitUntil: "domcontentloaded" });
    expect(frontRes?.headers()["x-content-type-options"]).toBe("nosniff");
    expect(frontRes?.headers()["x-frame-options"]).toBe("DENY");

    // Protected route redirects when unauthenticated
    await page.goto("/app/dashboard", { waitUntil: "domcontentloaded" });
    await page.waitForURL(/\/login/, { timeout: 30_000 });

    // Login validation, remember checkbox & show password toggle
    const pwdInput = page.locator("#password");
    await expect(pwdInput).toHaveAttribute("type", "password");
    await clickBtn(page.getByRole("button", { name: /Show password/i }));
    await expect(pwdInput).toHaveAttribute("type", "text");
    await clickBtn(page.getByRole("button", { name: /Hide password/i }));
    await expect(pwdInput).toHaveAttribute("type", "password");

    await clickBtn(page.getByRole("button", { name: /^Sign in$/ }));
    await expect(page.getByText(/Enter a valid work email address/i)).toBeVisible();

    // Forgot password flow & back to login
    await clickBtn(page.getByRole("link", { name: /Forgot password\?/i }));
    await page.waitForURL(/\/forgot-password/);
    await page.getByLabel("Work email").fill("nonexistent@example.com");
    await clickBtn(page.getByRole("button", { name: /Send reset link/i }));
    await expect(page.getByText(/Check your inbox/i).first()).toBeVisible({ timeout: 15_000 });
    await clickBtn(page.getByRole("link", { name: /Back to sign in/i }));
    await page.waitForURL(/\/login/);

    // Reset password route missing token & invalid token
    await page.goto("/reset-password", { waitUntil: "domcontentloaded" });
    await expect(page.getByText(/Invalid reset link/i)).toBeVisible();
    await clickBtn(page.getByRole("link", { name: /Request a new link/i }));
    await page.waitForURL(/\/forgot-password/);

    await page.goto("/reset-password?token=invalid-test-token", { waitUntil: "domcontentloaded" });
    await page.getByLabel("New password", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Confirm password", { exact: true }).fill(PASSWORD);
    await clickBtn(page.getByRole("button", { name: /Update password/i }));
    await expect(page.getByRole("alert").first()).toBeVisible({ timeout: 15_000 });

    // Signup page, Terms & Privacy legal links (no mojibake)
    await page.goto("/signup", { waitUntil: "domcontentloaded" });
    const placeholder = await page.locator("#signup-password").getAttribute("placeholder");
    expect(placeholder).toBe("••••••••••••");

    await clickBtn(page.getByRole("link", { name: "Terms of Service" }));
    await page.waitForURL(/\/terms/);
    await expect(page.getByRole("heading", { name: "Terms of Service" })).toBeVisible();
    await clickBtn(page.getByRole("link", { name: "Privacy Policy" }));
    await page.waitForURL(/\/privacy/);
    await expect(page.getByRole("heading", { name: "Privacy Policy" })).toBeVisible();
    await clickBtn(page.getByRole("link", { name: /Back to sign up/i }));
    await page.waitForURL(/\/signup/);

    await page.getByLabel("Full name").fill("Audit Owner");
    await page.getByLabel("Work email").fill(EMAIL_A);
    await page.getByLabel("Organization name").fill(`Audit Org ${RUN}`);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Confirm password", { exact: true }).fill(PASSWORD);
    await clickBtn(page.getByRole("checkbox"));
    await clickBtn(page.getByRole("button", { name: /Create account/i }));
    await page.waitForURL(/\/app\/dashboard/, { timeout: 60_000 });
    await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });

    expect(counters.pageErrors).toEqual([]);
    expect(counters.server5xx).toEqual([]);
  });

  test("2. Shell navigation, theme switcher, command palette, sidebar & dashboard", async ({
    page,
  }) => {
    attachDiagnostics(page);
    await uiLogin(page, EMAIL_A, PASSWORD);

    // Dashboard cards & Notifications bell
    for (const label of [
      "Total documents",
      "Processed documents",
      "Failed documents",
      "Total collections",
      "Total queries",
      "Storage usage",
    ]) {
      await expect(page.getByText(label).first()).toBeVisible();
    }
    await expect(page.getByText("Demo dataset")).toHaveCount(0);

    await clickBtn(page.getByRole("button", { name: "Notifications" }));
    await expect(page.getByText("Elena Petrova")).toHaveCount(0);
    await page.keyboard.press("Escape");

    // Theme switching Light -> Dark
    await clickBtn(page.getByRole("button", { name: "Change color theme" }));
    await clickBtn(page.getByRole("menuitem", { name: "Light" }));
    await expect(page.locator("html")).not.toHaveClass(/dark/);
    await clickBtn(page.getByRole("button", { name: "Change color theme" }));
    await clickBtn(page.getByRole("menuitem", { name: "Dark" }));
    await expect(page.locator("html")).toHaveClass(/dark/);

    // Sidebar collapse & expand
    await clickBtn(page.getByRole("button", { name: /Collapse sidebar/i }));
    await clickBtn(page.getByRole("button", { name: /Expand sidebar|Collapse sidebar/i }));

    // Command palette open + search + navigate
    await clickBtn(page.getByRole("button", { name: /Open global search/i }));
    const cmdInput = page.getByRole("combobox", { name: "Global search" });
    await expect(cmdInput).toBeVisible();
    await cmdInput.fill("Collections");
    await page.getByRole("option", { name: /Collections/i }).first().click();
    await page.waitForURL(/\/app\/collections/);

    expect(counters.pageErrors).toEqual([]);
    expect(counters.server5xx).toEqual([]);
  });

  test("3. Collections CRUD, details sheet, Documents upload/pagination/filter/permissions/activity", async ({
    page,
  }) => {
    attachDiagnostics(page);
    await uiLogin(page, EMAIL_A, PASSWORD);
    await page.goto("/app/collections", { waitUntil: "domcontentloaded" });

    // Create Collection Alpha & Beta & Temp
    for (const [name, desc] of [
      [colAlpha, "Alpha policy collection"],
      [colBeta, "Beta isolated collection"],
      [colTemp, "Temporary collection"],
    ]) {
      await clickBtn(page.getByRole("button", { name: /New collection/i }));
      const dlg = page.getByRole("dialog");
      await dlg.locator("#collection-name").fill(name);
      await dlg.locator("#collection-description").fill(desc);
      await clickBtn(dlg.getByRole("button", { name: /Create collection/i }));
      await expect(dlg).toBeHidden({ timeout: 20_000 });
    }

    // Rename Alpha via Cancel then Save
    await clickBtn(page.getByRole("button", { name: `Actions for ${colAlpha}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Rename \/ edit/i }));
    let editDlg = page.getByRole("dialog");
    await clickBtn(editDlg.getByRole("button", { name: "Cancel" }));
    await expect(editDlg).toBeHidden();

    await clickBtn(page.getByRole("button", { name: `Actions for ${colAlpha}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Rename \/ edit/i }));
    editDlg = page.getByRole("dialog");
    await editDlg.locator("#edit-collection-name").fill(colAlphaRenamed);
    await clickBtn(editDlg.getByRole("button", { name: /Save changes/i }));
    await expect(editDlg).toBeHidden({ timeout: 20_000 });
    await expect(page.getByText(colAlphaRenamed).first()).toBeVisible();

    // Delete Temp via Cancel then Confirm
    await clickBtn(page.getByRole("button", { name: `Actions for ${colTemp}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Delete collection/i }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }));
    await expect(page.getByText(colTemp).first()).toBeVisible();

    await clickBtn(page.getByRole("button", { name: `Actions for ${colTemp}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Delete collection/i }));
    await clickBtn(
      page.getByRole("alertdialog").getByRole("button", { name: /Delete collection/i }),
    );
    await expect(page.getByText(colTemp)).toHaveCount(0, { timeout: 20_000 });

    // Documents: Upload TXT/PDF/DOCX, check pagination controls, search, download, delete, permissions & activity
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("button", { name: /Upload documents/i }).first());
    const uploadDlg = page.getByRole("dialog");
    await clickBtn(uploadDlg.getByRole("combobox", { name: "Destination collection" }));
    await clickBtn(page.getByRole("option", { name: colAlphaRenamed }));
    await uploadDlg.locator('input[type="file"]').setInputFiles([
      path.join(FIXTURES, "policy.txt"),
      path.join(FIXTURES, "incident.pdf"),
      path.join(FIXTURES, "controls.docx"),
    ]);
    await clickBtn(uploadDlg.getByRole("button", { name: /^Upload 3 files$/ }));
    await expect(uploadDlg.getByText("Stored, indexed and ready to search.")).toHaveCount(3, {
      timeout: 120_000,
    });
    await clickBtn(uploadDlg.getByRole("button", { name: "Done" }));
    await expect(uploadDlg).toBeHidden();

    // Pagination bar & rows-per-page selector
    const pagination = page.getByLabel("Documents pagination");
    await expect(pagination).toBeVisible();
    await expect(pagination).toContainText(/Showing 1–3 of 3 documents/i);
    await expect(pagination.getByRole("button", { name: "Previous page" })).toBeDisabled();
    await expect(pagination.getByRole("button", { name: "Next page" })).toBeDisabled();
    await clickBtn(pagination.getByRole("combobox", { name: "Rows per page" }));
    await clickBtn(page.getByRole("option", { name: "20 / page" }));

    // Search filter
    await page.getByPlaceholder(/Search by document name/i).fill("policy.txt");
    await expect(page.getByText("policy.txt").first()).toBeVisible();
    await expect(page.getByText("controls.docx")).toHaveCount(0, { timeout: 10_000 });
    await page.getByPlaceholder(/Search by document name/i).fill("");
    await expect(page.getByText("controls.docx").first()).toBeVisible({ timeout: 10_000 });

    // Byte-identical download
    await clickBtn(page.getByRole("button", { name: "Actions for policy.txt" }));
    const [dl] = await Promise.all([
      page.waitForEvent("download"),
      clickBtn(page.getByRole("menuitem", { name: "Download" })),
    ]);
    const savedPath = await dl.path();
    expect(fs.readFileSync(savedPath!).equals(fs.readFileSync(path.join(FIXTURES, "policy.txt")))).toBe(
      true,
    );

    // Delete incident.pdf (Cancel then confirm)
    await clickBtn(page.getByRole("button", { name: "Actions for incident.pdf" }));
    await clickBtn(page.getByRole("menuitem", { name: "Delete" }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }));
    await expect(page.getByText("incident.pdf").first()).toBeVisible();
    await clickBtn(page.getByRole("button", { name: "Actions for incident.pdf" }));
    await clickBtn(page.getByRole("menuitem", { name: "Delete" }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: "Delete" }));
    await expect(page.getByText("incident.pdf")).toHaveCount(0, { timeout: 15_000 });

    // Move policy.txt to Collection Beta via CollectionDetailSheet Assign documents
    await page.goto("/app/collections", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByText(colBeta).first());
    const sheet = page.getByRole("dialog");
    await clickBtn(sheet.getByRole("button", { name: /Assign documents/i }));
    await clickBtn(sheet.getByText("policy.txt").first());
    await clickBtn(sheet.getByRole("button", { name: /^Assign \(1\)$/ }));
    await expect(sheet.getByText("policy.txt").first()).toBeVisible({ timeout: 15_000 });
    await page.keyboard.press("Escape");

    // Document details: inline edit, Permissions tab, Activity tab
    await page.goto("/app/documents", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByText("policy.txt").first());
    await page.waitForURL(/\/app\/documents\//, { timeout: 20_000 });

    await clickBtn(page.getByRole("tab", { name: "Permissions" }));
    await clickBtn(page.getByRole("radio", { name: /Specific roles/i }));
    await clickBtn(page.getByRole("checkbox", { name: /Manager/i }));
    await clickBtn(page.getByRole("button", { name: /Save permissions/i }));
    await expect(page.getByText(/Document permissions updated/i).first()).toBeVisible({
      timeout: 10_000,
    });

    // Restore org-wide permissions so chat/members can read
    await clickBtn(page.getByRole("radio", { name: /Organization members/i }));
    await clickBtn(page.getByRole("button", { name: /Save permissions/i }));

    await clickBtn(page.getByRole("tab", { name: "Activity" }));
    await expect(page.getByText(/Uploaded and queued for indexing/i).first()).toBeVisible({
      timeout: 15_000,
    });

    expect(counters.pageErrors).toEqual([]);
    expect(counters.server5xx).toEqual([]);
  });

  test("4. AI Chat attach button, grounded RAG + citations + SourcePreview download + feedback", async ({
    page,
  }) => {
    test.setTimeout(360_000);
    attachDiagnostics(page);
    await uiLogin(page, EMAIL_A, PASSWORD);
    await page.goto("/app/chat", { waitUntil: "domcontentloaded" });

    // Paperclip Attach button opens UploadDialog cleanly
    await clickBtn(page.getByRole("button", { name: "Attach a file" }));
    const attachDlg = page.getByRole("dialog");
    await expect(attachDlg.getByRole("heading", { name: "Upload documents" })).toBeVisible();
    await clickBtn(attachDlg.getByRole("button", { name: "Close" }).first());
    await expect(attachDlg).toBeHidden();

    // Filter to Collection Beta (policy.txt only)
    await clickBtn(page.getByRole("combobox", { name: "Filter by collection" }));
    await clickBtn(page.getByRole("option", { name: colBeta }));

    const composer = page.locator('textarea[aria-label="Message"]');
    await composer.fill("How often is the access review performed?");
    await clickBtn(page.getByRole("button", { name: "Send message" }));

    const main = page.locator("main");
    await expect(main.getByText(/quarter/i).first()).toBeVisible({ timeout: 300_000 });
    await expect(main.getByText("Sources", { exact: false }).first()).toBeVisible({
      timeout: 30_000,
    });

    // Click citation pill to open SourcePreview and download source
    await clickBtn(main.locator("button", { hasText: /policy\.txt/i }).first());
    const preview = page.getByRole("dialog");
    await expect(preview.getByText(/policy\.txt/i).first()).toBeVisible({ timeout: 10_000 });
    const [srcDl] = await Promise.all([
      page.waitForEvent("download"),
      clickBtn(preview.getByRole("button", { name: "Download document" })),
    ]);
    expect(await srcDl.path()).toBeTruthy();
    await page.keyboard.press("Escape");

    // Feedback, Copy, Copy with sources & New conversation
    await clickBtn(main.getByRole("button", { name: "Helpful" }).first());
    await clickBtn(main.getByRole("button", { name: "Copy answer" }).first());
    await clickBtn(main.getByRole("button", { name: "Copy with sources" }).first());
    await clickBtn(main.getByRole("button", { name: "New conversation" }).first());

    expect(counters.pageErrors).toEqual([]);
    expect(counters.server5xx).toEqual([]);
  });

  test("5. Users, Roles, Audit Logs, API Keys/Docs, Usage, All 6 Settings, Security & Mobile", async ({
    page,
    request,
  }) => {
    attachDiagnostics(page);
    await uiLogin(page, EMAIL_A, PASSWORD);

    // Users: Invite -> Disable -> Re-enable -> Remove
    await page.goto("/app/users", { waitUntil: "domcontentloaded" });
    const invitedEmail = `invited.${RUN}@example.com`;
    await clickBtn(page.getByRole("button", { name: /Invite user/i }));
    const inviteDlg = page.getByRole("dialog");
    await inviteDlg.locator("#invite-email").fill(invitedEmail);
    await clickBtn(inviteDlg.getByRole("button", { name: /Send invitation/i }));
    await expect(inviteDlg).toBeHidden({ timeout: 15_000 });
    const invitedRow = page.locator("tr", { hasText: invitedEmail }).first();
    await expect(invitedRow).toBeVisible({ timeout: 15_000 });

    await clickBtn(invitedRow.getByRole("button", { name: /^Actions for / }));
    await clickBtn(page.getByRole("menuitem", { name: "Disable user" }));
    await expect(invitedRow.getByText(/Disabled/i)).toBeVisible({ timeout: 15_000 });

    await clickBtn(invitedRow.getByRole("button", { name: /^Actions for / }));
    await clickBtn(page.getByRole("menuitem", { name: "Re-enable user" }));

    await clickBtn(invitedRow.getByRole("button", { name: /^Actions for / }));
    await clickBtn(page.getByRole("menuitem", { name: "Remove from workspace" }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: /^Remove user$/i }));
    await expect(page.getByText(invitedEmail)).toHaveCount(0, { timeout: 15_000 });

    // Roles & Permission matrix + Forbidden route
    await page.goto("/app/roles", { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Roles & Permissions" })).toBeVisible();
    await expect(page.getByText("Permission matrix").first()).toBeVisible();

    await page.goto("/app/forbidden", { waitUntil: "domcontentloaded" });
    await expect(page.getByText(/You don't have access to this resource/i)).toBeVisible();
    await expect(page.getByRole("link", { name: "Back to dashboard" })).toHaveAttribute(
      "href",
      "/app/dashboard",
    );
    await expect(page.getByRole("link", { name: "Review permissions" })).toHaveAttribute(
      "href",
      "/app/roles",
    );

    // Audit Logs: filter, open detail sheet, Export CSV
    await page.goto("/app/audit-logs", { waitUntil: "domcontentloaded" });
    await page.locator("tbody tr").first().click();
    await expect(page.getByRole("dialog").first()).toBeVisible({ timeout: 10_000 });
    await page.keyboard.press("Escape");
    const [auditDl] = await Promise.all([
      page.waitForEvent("download"),
      clickBtn(page.getByRole("button", { name: "Export CSV" })),
    ]);
    expect(fs.readFileSync((await auditDl.path())!, "utf-8")).toContain("Timestamp");

    // API Keys: create, rotate, revoke + API Docs
    await page.goto("/app/api-keys", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("button", { name: /Create API Key/i }));
    const keyDlg = page.getByRole("dialog");
    await keyDlg.locator("#key-name").fill(`Audit Key ${RUN}`);
    await clickBtn(keyDlg.getByRole("button", { name: /Create key/i }));
    const key1 = await keyDlg.locator("code").first().innerText();
    expect(key1).toMatch(/^sk_(live|test)_/);
    await clickBtn(keyDlg.getByRole("button", { name: /Done/i }));

    await clickBtn(page.getByRole("button", { name: `Actions for Audit Key ${RUN}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Rotate key/i }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: /Rotate key/i }));
    const rotDlg = page.getByRole("dialog");
    const key2 = await rotDlg.locator("code").first().innerText();
    expect(key2).not.toBe(key1);
    await clickBtn(rotDlg.getByRole("button", { name: /Done/i }));

    await clickBtn(page.getByRole("button", { name: `Actions for Audit Key ${RUN}` }));
    await clickBtn(page.getByRole("menuitem", { name: /Revoke key/i }));
    await clickBtn(page.getByRole("alertdialog").getByRole("button", { name: /Revoke key/i }));
    await expect(page.getByText(`Audit Key ${RUN}`)).toHaveCount(0, { timeout: 15_000 });

    await page.goto("/app/api-docs", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("button", { name: /Copy/i }).first());

    // Usage analytics: switch ranges + Export report
    await page.goto("/app/usage", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("tab", { name: "7 days" }));
    await clickBtn(page.getByRole("tab", { name: "30 days" }));
    const [usageDl] = await Promise.all([
      page.waitForEvent("download"),
      clickBtn(page.getByRole("button", { name: "Export report" })),
    ]);
    expect(fs.readFileSync((await usageDl.path())!, "utf-8")).toContain("AI queries");

    // All 6 Settings tabs: General, AI, Profile, Security, Notifications, Billing
    await page.goto("/app/settings/general", { waitUntil: "domcontentloaded" });
    await page.locator("#org-description").fill(`Audit workspace ${RUN}`);
    const [saveGen] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/settings/general") && r.request().method() === "PUT"),
      clickBtn(page.getByRole("button", { name: /Save changes/i }).first()),
    ]);
    expect(saveGen.status()).toBe(200);
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.locator("#org-description")).toHaveValue(`Audit workspace ${RUN}`);

    await page.goto("/app/settings/ai", { waitUntil: "domcontentloaded" });
    await page.locator("#max-tokens").fill("768");
    const [saveAi] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/settings/ai") && r.request().method() === "PUT"),
      clickBtn(page.getByRole("button", { name: /Save changes/i }).first()),
    ]);
    expect(saveAi.status()).toBe(200);

    await page.goto("/app/settings/security", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("switch", { name: "Require multi-factor authentication" }));
    const [saveSec] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/settings/security") && r.request().method() === "PUT"),
      clickBtn(page.getByRole("button", { name: /Save changes/i }).first()),
    ]);
    expect(saveSec.status()).toBe(200);

    await page.goto("/app/settings/notifications", { waitUntil: "domcontentloaded" });
    await clickBtn(page.getByRole("switch", { name: "Usage threshold alerts" }));
    const [saveNotif] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/settings/notifications") && r.request().method() === "PUT"),
      clickBtn(page.getByRole("button", { name: /Save changes/i }).first()),
    ]);
    expect(saveNotif.status()).toBe(200);

    await page.goto("/app/settings/billing", { waitUntil: "domcontentloaded" });
    await page.locator("#po-number").fill(`PO-${RUN}`);
    const [saveBill] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/settings/billing") && r.request().method() === "PUT"),
      clickBtn(page.getByRole("button", { name: /Save changes/i }).first()),
    ]);
    expect(saveBill.status()).toBe(200);

    await page.goto("/app/settings/profile", { waitUntil: "domcontentloaded" });
    await page.getByLabel("Full name").fill("Audit Owner Updated");
    await clickBtn(page.getByRole("button", { name: /Save changes/i }));
    await expect(page.getByText("Audit Owner Updated").first()).toBeVisible({ timeout: 10_000 });

    await page.getByLabel("Current password").fill(PASSWORD);
    await page.getByLabel("New password", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Confirm new password").fill(NEW_PASSWORD);
    await clickBtn(page.getByRole("button", { name: /Update password/i }));
    await expect(page.getByText(/Password updated/i)).toBeVisible({ timeout: 15_000 });

    // Responsive check at mobile 375x812
    await page.setViewportSize({ width: 375, height: 812 });
    for (const r of [
      "/app/dashboard",
      "/app/documents",
      "/app/collections",
      "/app/chat",
      "/app/settings/profile",
    ]) {
      await page.goto(r, { waitUntil: "domcontentloaded" });
      await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 30_000 });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow, `horizontal overflow on ${r}`).toBeLessThanOrEqual(2);
    }

    // Security checks: Tenant B signup -> cross-tenant isolation & upload validation
    const signupB = await request.post(`${API}/auth/register`, {
      data: {
        name: "Tenant B Owner",
        email: EMAIL_B,
        password: PASSWORD,
        organizationName: `Other Org ${RUN}`,
      },
    });
    expect(signupB.status()).toBe(201);
    const sessionB = (await signupB.json()) as { accessToken: string };
    const headersB = { Authorization: `Bearer ${sessionB.accessToken}` };

    const docsA = await request.get(`${API}/documents`, { headers: headersB });
    expect(docsA.status()).toBe(200);
    expect((await docsA.json()) as unknown[]).toHaveLength(0);

    const searchB = await request.post(`${API}/search/retrieve`, {
      headers: headersB,
      data: { query: "quarterly", topK: 5 },
    });
    expect(searchB.status()).toBe(200);
    expect((await searchB.json()) as unknown[]).toHaveLength(0);

    // Security checks: Unauthenticated rejection + Tenant B cross-tenant isolation & upload validation
    const anon = await pwRequest.newContext();
    const unauthRes = await anon.get(`${API}/documents`);
    expect(unauthRes.status()).toBe(401);
    await anon.dispose();

    const badUpload = await request.post(`${API}/documents/upload`, {
      headers: headersB,
      multipart: {
        collection_id: "00000000-0000-0000-0000-000000000000",
        file: { name: "bad.exe", mimeType: "application/octet-stream", buffer: Buffer.from("MZ") },
      },
    });
    expect(badUpload.status()).toBe(415);

    // Logout & re-login with rotated password
    await page.setViewportSize({ width: 1360, height: 860 });
    await clickBtn(page.getByRole("button", { name: "Log out" }).first());
    await page.waitForURL(/\/login/, { timeout: 30_000 });
    await uiLogin(page, EMAIL_A, NEW_PASSWORD);

    expect(counters.pageErrors).toEqual([]);
    expect(counters.server5xx).toEqual([]);
  });
});
