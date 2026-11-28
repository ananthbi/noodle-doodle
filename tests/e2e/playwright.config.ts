import { defineConfig, devices } from "@playwright/test";

/**
 * Full-stack journeys (QA Q-1) against an already running compose stack (`make dev`):
 *   web   E2E_BASE_URL     (default http://localhost:3000)
 *   api   API_URL          (default http://localhost:8000)
 *   mocks MOCK_VENDOR_URL  (default http://localhost:8900; hosted KYC page, PayPal approve page, delivery log)
 *
 * There is no `webServer` block on purpose: the stack is started by compose, not by Playwright. The journeys are
 * stateful (one case per test), so they run serially in one worker. Reports go to tests/e2e/playwright-report/
 * (uploaded by .github/workflows/e2e.yml).
 */
const baseURL = process.env.E2E_BASE_URL ?? "http://localhost:3000";

export default defineConfig({
  testDir: "./specs",
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  // J1 spans intake, four checks, a decision and an async payment webhook.
  timeout: 180_000,
  expect: { timeout: 30_000 },
  reporter: process.env.CI
    ? [["list"], ["html", { open: "never", outputFolder: "playwright-report" }], ["junit", { outputFile: "test-results/junit.xml" }]]
    : [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]],
  outputDir: "test-results",
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
