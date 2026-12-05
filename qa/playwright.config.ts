import { defineConfig } from "@playwright/test";

/**
 * SecureRAG QA harness — isolated from the app itself.
 *
 * Projects:
 *  - local: Next.js dev server (http://localhost:3000) + FastAPI (http://localhost:8000)
 *  - prod: read-only smoke tests against the deployed frontend/backend.
 *
 * Env overrides:
 *  QA_APP_URL   — frontend base URL (local default http://localhost:3000)
 *  QA_API_URL   — backend base URL (local default http://localhost:8000;
 *                 prod default https://securerag-3sxo.onrender.com)
 *  QA_EMAIL / QA_PASSWORD / QA_ORG — designated test account
 */
export default defineConfig({
  testDir: "./tests",
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: false,
  retries: 0,
  reporter: [["list"], ["html", { open: "never", outputFolder: "report" }]],
  use: {
    headless: true,
    viewport: { width: 1360, height: 860 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    actionTimeout: 15_000,
    navigationTimeout: 60_000,
  },
  outputDir: "results",
  projects: [
    {
      name: "local",
      use: { baseURL: process.env.QA_APP_URL ?? "http://localhost:3000" },
      testMatch: /tests[\\/]local[\\/].*\.spec\.ts/,
    },
    {
      name: "prod",
      use: { baseURL: process.env.QA_APP_URL ?? "https://securerag-app.vercel.app" },
      testMatch: /tests[\\/]prod[\\/].*\.spec\.ts/,
    },
  ],
});
