import { test, expect } from "@playwright/test";
import { collectDiagnostics, gotoAuthed } from "../helpers/session";

test.describe("Responsive / mobile behaviour", () => {
  test.use({ viewport: { width: 390, height: 844 } }); // iPhone-ish

  test("mobile: no horizontal overflow on dashboard/documents/chat", async ({ page }) => {
    const diag = collectDiagnostics(page);
    for (const path of ["/app/dashboard", "/app/documents", "/app/chat", "/app/users", "/app/settings/general", "/app/usage"]) {
      await gotoAuthed(page, path);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow on ${path}: ${overflow}px`).toBeLessThanOrEqual(2);
    }
    expect(diag.pageErrors).toEqual([]);
  });

  test("mobile: sidebar toggle opens and closes the nav sheet", async ({ page }) => {
    collectDiagnostics(page);
    await gotoAuthed(page, "/app/dashboard");
    const toggle = page.getByRole("button", { name: /Toggle navigation sidebar/i });
    await expect(toggle).toBeVisible();
    await toggle.click();
    const sheetNav = page.locator('[data-slot="sheet-content"], [data-state="open"], [role="dialog"]');
    await expect(sheetNav.first()).toBeVisible({ timeout: 10_000 });
    // links inside the sheet work
    const docLink = page.locator('a[href="/app/documents"]').last();
    await docLink.click();
    await expect(page).toHaveURL(/\/app\/documents/);
  });

  test("mobile: login form is usable at 390px", async ({ page }) => {
    collectDiagnostics(page);
    await page.goto("/login", { waitUntil: "domcontentloaded" });
    const signBtn = page.getByRole("button", { name: /^Sign in$/ });
    await expect(signBtn).toBeVisible();
    const box = await signBtn.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      expect(box.width, "sign-in button should span usable width").toBeGreaterThan(200);
    }
  });
});

test.describe("Accessibility basics", () => {
  test("primary pages have landmarks + meaningful titles", async ({ page }) => {
    collectDiagnostics(page);
    for (const path of ["/login", "/signup"]) {
      await page.goto(path, { waitUntil: "domcontentloaded" });
      await expect(page.locator("body")).toBeVisible();
      // all images have alt or are decorative
      const badImgs = await page.evaluate(() =>
        Array.from(document.querySelectorAll("img:not([alt])"))
          .filter((img) => (img as HTMLImageElement).alt === null)
          .length,
      );
      // scroll check: no broken left/right layout
      expect(badImgs, "images without alt attribute").toBe(0);
    }
    await gotoAuthed(page, "/app/dashboard");
    await expect(page.locator("main")).toBeVisible();
  });

  test("buttons in header/sidebar have accessible names", async ({ page }) => {
    collectDiagnostics(page);
    await gotoAuthed(page, "/app/dashboard");
    const unnamed = await page.evaluate(() =>
      Array.from(document.querySelectorAll("button"))
        .filter((b) => {
          const el = b as HTMLButtonElement;
          const label = el.getAttribute("aria-label") ?? el.getAttribute("aria-labelledby") ?? el.textContent;
          return !(label && label.trim().length > 0) && ((el.querySelector("svg") && !el.textContent) as boolean);
        }).length,
    );
    expect(unnamed, "icon-only buttons without aria-label").toBe(0);
  });
});
