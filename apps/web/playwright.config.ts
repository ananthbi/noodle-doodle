import { defineConfig, devices } from "@playwright/test";

/**
 * Web-only journey tests: the API is stubbed with `page.route`, so these run without the backend. The full-stack J1
 * E2E (compose) lives in tests/e2e (QA lane) and reuses the same data-testid contract.
 */
const port = Number(process.env.WEB_PORT ?? 3100);

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: `node node_modules/next/dist/bin/next start --port ${port}`,
    url: `http://127.0.0.1:${port}/healthz`,
    reuseExistingServer: !process.env.CI,
    // ENV=test enables the dev-only staff sign-in for the reviewer-console journeys (never set in sandbox/prod).
    env: { NEXT_PUBLIC_API_URL: "http://api.test.invalid", ENV: "test" },
    timeout: 60_000,
  },
});
