import { test, expect } from "@playwright/test";
import { apiLogin, runId } from "../helpers/session";

/**
 * Full authentication flow — exercises the real login UI (not the API shortcut).
 */

let RUN: string;
test.beforeAll(() => {
  RUN = runId();
});

/** Wait for Next.js dev-mode hydration before interacting (prevents value wipes). */
async function gotoHydrated(page: import("@playwright/test").Page, path: string) {
  await page.goto(path, { waitUntil: "domcontentloaded" });
  await page.waitForLoadState("networkidle", { timeout: 30_000 }).catch(() => undefined);
  await page.waitForTimeout(350);
}

const passwordBox = (page: import("@playwright/test").Page) =>
  page.getByRole("textbox", { name: "Password", exact: true });

test.describe("Authentication — login UI", () => {
  test.beforeEach(async ({ page }) => {
    await gotoHydrated(page, "/login");
  });

  test("login page renders with all interactive elements", async ({ page }) => {
    await expect(page.getByRole("heading", { name: "Sign in to your workspace" })).toBeVisible();
    await expect(page.getByLabel("Work email")).toBeVisible();
    await expect(passwordBox(page)).toBeVisible();
    await expect(page.getByRole("button", { name: /^Sign in$/ })).toBeEnabled();
    await expect(page.getByRole("button", { name: /Google/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /GitHub/ })).toBeVisible();
    await expect(page.getByRole("link", { name: "Forgot password?" })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
    await expect(page.getByRole("link", { name: "Create an account" })).toHaveAttribute(
      "href",
      "/signup",
    );
    const remember = page.getByRole("checkbox", { name: /Keep me signed in/i });
    await expect(remember).toBeVisible();
    // default value is true; toggling works both ways
    await expect(remember).toBeChecked();
    await remember.click();
    await expect(remember).not.toBeChecked();
    await remember.click();
    await expect(remember).toBeChecked();
  });

  test("client-side validation rejects invalid email / short password", async ({ page }) => {
    await page.getByLabel("Work email").fill("not-an-email");
    await passwordBox(page).fill("12345");
    await page.getByRole("button", { name: /^Sign in$/ }).click();
    const formError = page.locator('form [role="alert"]');
    const messages = await formError.allTextContents();
    expect(messages.join(" "), "field errors: " + messages.join(" | ")).toMatch(/valid work email/i);
    expect(messages.join(" ")).toMatch(/at least 6/i);
    await expect(page).toHaveURL(/\/login$/);
  });

  test("invalid credentials surface a server error message", async ({ page }) => {
    await page.getByLabel("Work email").fill(`qa-invalid-${RUN}@securerag-test.io`);
    await passwordBox(page).fill("WrongPassword!1");
    await page.getByRole("button", { name: /^Sign in$/ }).click();
    await expect(page.getByText(/invalid|incorrect|failed|credential/i, { exact: false })).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);
  });

  test("valid credentials log in and land on the dashboard", async ({ page }) => {
    await page.getByLabel("Work email").fill("qa-local@securerag-test.io");
    await passwordBox(page).fill("QaSecure!2026");
    await page.getByRole("button", { name: /^Sign in$/ }).click();
    await page.waitForURL(/\/app\/dashboard/, { timeout: 30_000 });
    await expect(page).toHaveURL(/\/app\/dashboard/);
    // session persists across reloads (ambient cookie based)
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page).toHaveURL(/\/app\/dashboard/);
    await expect(page.getByText("Loading your workspace")).toBeHidden();
  });

  test("password visibility toggle works", async ({ page }) => {
    const pw = passwordBox(page);
    await pw.fill("Whatever!123");
    const toggle = page.getByRole("button", { name: /show password|hide password/i });
    await toggle.click();
    const type = await pw.getAttribute("type");
    expect(type).toBe("text");
    await toggle.click();
    expect(await pw.getAttribute("type")).toBe("password");
  });

  test("unauthenticated /app routes redirect to /login", async ({ page }) => {
    await page.context().clearCookies();
    await gotoHydrated(page, "/app/dashboard");
    await page.waitForURL(/\/login/, { timeout: 20_000 });
    await expect(page).toHaveURL(/\/login/);
  });
});

test.describe("Authentication — signup UI", () => {
  test("signup form validates password strength + mismatch", async ({ page }) => {
    await gotoHydrated(page, "/signup");
    await page.getByLabel("Full name").fill("QA Regress Owner");
    await page.getByLabel("Work email").fill(`qa-signup-weak-${RUN}@securerag-test.io`);
    await page.getByLabel("Organization name").fill("QA Organism");
    await passwordBox(page).fill("weak-password-only");
    await page.getByRole("textbox", { name: "Confirm password" }).fill("weak-password-only");
    await page.getByRole("checkbox", { name: /agree/i }).check();
    await page.getByRole("button", { name: /Create account/i }).click();
    await expect(page.getByText(/at least 12|uppercase|number/i, { exact: false })).toBeVisible();
    await expect(page).toHaveURL(/\/signup$/);
  });

  test("policy-agreement is required before submit", async ({ page }) => {
    await gotoHydrated(page, "/signup");
    await page.getByLabel("Full name").fill("QA Regress Owner");
    await page.getByLabel("Work email").fill(`qa-signup-terms-${RUN}@securerag-test.io`);
    await page.getByLabel("Organization name").fill("QA Organism");
    await passwordBox(page).fill("QaSignup!2026Secure");
    await page.getByRole("textbox", { name: "Confirm password" }).fill("QaSignup!2026Secure");
    await page.getByRole("button", { name: /Create account/i }).click();
    await expect(page.getByText(/accept the terms/i, { exact: false })).toBeVisible();
    await expect(page).toHaveURL(/\/signup$/);
  });

  test("successful signup creates the workspace and lands on dashboard", async ({ page }) => {
    await gotoHydrated(page, "/signup");
    const email = `qa-signup-ok-${RUN}@securerag-test.io`;
    await page.getByLabel("Full name").fill("QA Signup Owner");
    await page.getByLabel("Work email").fill(email);
    await page.getByLabel("Organization name").fill("QA Signup Org");
    await passwordBox(page).fill("QaSignup!2026Secure");
    await page.getByRole("textbox", { name: "Confirm password" }).fill("QaSignup!2026Secure");
    await page.getByRole("checkbox", { name: /agree/i }).check();
    await page.getByRole("button", { name: /Create account/i }).click();
    await page.waitForURL(/\/app\/dashboard/, { timeout: 40_000 });
    await expect(page).toHaveURL(/\/app\/dashboard/);
  });
});

test.describe("Authentication — forgot / reset password", () => {
  test("forgot-password form renders and accepts a request", async ({ page }) => {
    await gotoHydrated(page, "/forgot-password");
    await expect(page.getByRole("button", { name: /Send reset link/i })).toBeVisible();
    await page.getByLabel("Work email").fill("qa-local@securerag-test.io");
    await page.getByRole("button", { name: /Send reset link/i }).click();
    await expect(
      page.getByText(/check your inbox|reset link/i, { exact: false }),
    ).toBeVisible({ timeout: 20_000 });
  });

  test("reset-password without a token shows the invalid-link state", async ({ page }) => {
    await gotoHydrated(page, "/reset-password");
    await expect(page.getByText(/Invalid reset link/i)).toBeVisible();
    await expect(page.getByRole("link", { name: "Request a new link" })).toBeVisible();
    await page.getByRole("link", { name: "Request a new link" }).click();
    await page.waitForURL(/forgot-password/, { timeout: 15_000 });
  });

  test("reset-password rejects invalid tokens with a server error, not a crash", async ({ page }) => {
    await gotoHydrated(page, `/reset-password?token=not-a-real-token`);
    await page.getByRole("textbox", { name: "New password" }).fill("QaReset!2026NewPass");
    await page.getByRole("textbox", { name: "Confirm password" }).fill("QaReset!2026NewPass");
    await page.getByRole("button", { name: /Update password/i }).click();
    await expect(page.getByRole("alert").or(page.locator('[role="alert"]')).first()).toBeVisible({ timeout: 20_000 });
    await expect(page).toHaveURL(/\/reset-password/);
    await expect(page.getByText(/Password updated/i)).toBeHidden();
  });
});

test.describe("Authentication — logout", () => {
  test("sidebar logout button clears the session and redirects to /login", async ({ page }) => {
    await apiLogin(page);
    await gotoHydrated(page, "/app/dashboard");
    await expect(page.getByText("Loading your workspace")).toBeHidden();
    await page.getByRole("button", { name: "Log out" }).first().click();
    await page.waitForURL(/\/login/, { timeout: 20_000 });
    await expect(page).toHaveURL(/\/login/);
    await gotoHydrated(page, "/app/dashboard");
    await page.waitForURL(/\/login/, { timeout: 30_000 });
  });
});

test.describe("Authentication — OAuth buttons", () => {
  test("Google button redirects the browser to the backend OAuth start URL", async ({ page }) => {
    await gotoHydrated(page, "/login");
    const [target] = await Promise.all([
      page.waitForEvent("popup", { timeout: 20_000 }).catch(() => null),
      page.getByRole("button", { name: /Google/ }).click().then(() =>
        // navigation happens in the same page
        page.waitForURL(/:8000\/api\/v1\/auth\/oauth|accounts\.google/i, { timeout: 20_000 }).catch(() => null),
      ),
    ]);
    const url = page.url();
    expect(
      /:8000\/api\/v1\/auth\/oauth|accounts\.google/i.test(url),
      `expected redirect to backend OAuth start or Google, got: ${url}`,
    ).toBeTruthy();
    void target;
  });
});

test.describe("Authentication — session persistence & protected routes", () => {
  test("deep refresh of a protected route keeps the session", async ({ page }) => {
    await apiLogin(page);
    await gotoHydrated(page, "/app/settings/general");
    await expect(page).toHaveURL(/settings\/general/);
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page).toHaveURL(/settings\/general/);
  });
});
