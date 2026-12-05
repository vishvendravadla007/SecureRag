import type { Page, Response } from "@playwright/test";
import { expect } from "@playwright/test";

export const QA_API_URL = process.env.QA_API_URL ?? "http://localhost:8000";
/** Frontend base URL (matches the active Playwright project). */
export const QA_APP_URL = process.env.QA_APP_URL ?? "";

export const QA_EMAIL = process.env.QA_EMAIL ?? "qa-local@securerag-test.io";
export const QA_PASSWORD = process.env.QA_PASSWORD ?? "QaSecure!2026";

export type Diagnostics = {
  consoleErrors: string[];
  pageErrors: string[];
  failedRequests: { url: string; status: number; method: string }[];
};

/**
 * Attach console / network diagnostics to a page. Returns the collector; call
 * `printDiagnostics(diagnostics, label)` in teardown when writing QA artefacts.
 */
export function collectDiagnostics(page: Page): Diagnostics {
  const diag: Diagnostics = { consoleErrors: [], pageErrors: [], failedRequests: [] };
  page.on("console", (msg) => {
    if (msg.type() === "error") diag.consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => diag.pageErrors.push(String(err)));
  page.on("response", (res: Response) => {
    // 401/403/404 can be expected in tests; still record for the report.
    if (res.status() >= 400) {
      diag.failedRequests.push({
        url: res.url(),
        status: res.status(),
        method: res.request().method(),
      });
    }
  });
  return diag;
}

/**
 * Sign in through the API so the shared browser-context cookie jar receives the
 * session cookies (page.request shares cookie state with the BrowserContext).
 * Returns the session payload (accessToken etc.) for follow-up API calls.
 */
export async function apiLogin(page: Page, email = QA_EMAIL, password = QA_PASSWORD) {
  const res = await page.request.post(`${QA_API_URL}/api/v1/auth/login`, {
    data: { email, password, remember: true },
    failOnStatusCode: false,
  });
  expect(
    res.ok(),
    `API login failed with ${res.status()}: ${(await res.text()).slice(0, 200)}`,
  ).toBeTruthy();
  return (await res.json()) as {
    accessToken: string;
    user: { id: string; organizationId: string; role: string };
    organizations: { id: string; name: string }[];
  };
}

/** Authenticated page.goto: logs in via API first, then navigates. */
export async function gotoAuthed(page: Page, path: string) {
  await apiLogin(page);
  await page.goto(path, { waitUntil: "domcontentloaded" });
  // app layout hydration: session spinner disappears once /auth/me returns
  await expect(page.getByText("Loading your workspace")).toBeHidden({ timeout: 20_000 });
}

/** Bearer-backed request helper for API-level tests. */
export function bearer(accessToken: string): Record<string, string> {
  return { Authorization: `Bearer ${accessToken}` };
}

export async function authedRequest(
  page: Page,
  path: string,
  init: { method?: string; body?: unknown } = {},
) {
  const session = await apiLogin(page);
  const res = await page.request.fetch(`${QA_API_URL}/api/v1${path}`, {
    method: init.method ?? "GET",
    headers: bearer(session.accessToken),
    data: init.body === undefined ? undefined : JSON.stringify(init.body),
    failOnStatusCode: false,
  });
  return res;
}

/** Static-run unique prefix so repeated QA runs don't collide. */
export function runId(): string {
  return `qa-${Date.now().toString(36)}-${Math.floor(Math.random() * 1e4).toString(36)}`;
}

/**
 * In dev only, Next.js injects a `<nextjs-portal>` dev-tools element that can
 * intercept pointer events over header controls. Hide it deterministically.
 * Call this BEFORE the first navigation of the test.
 */
export async function hideNextDevOverlay(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const hide = () => {
      document.querySelectorAll("nextjs-portal").forEach((el) => {
        const style = (el as HTMLElement).style;
        if (style.display !== "none") style.setProperty("display", "none");
      });
    };
    new MutationObserver(hide).observe(document.documentElement, { childList: true, subtree: true });
    hide();
  });
}
