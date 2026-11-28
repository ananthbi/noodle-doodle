/**
 * J1 (US sole-prop candle maker) through the web app, with the API stubbed. Covers: notice before first input,
 * start, streamed agent messages, draft confirm, claim, check progress, decision, payment link, live + TTFT,
 * resume after refresh, and an axe WCAG 2.x A/AA scan at key steps.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { CASE_ID, installMockApi, type MockApi } from "./mockApi";

const DESCRIPTION =
  "I make soy candles and sell them on Instagram and at the farmers market. It's just me.";
const HANDLE = "instagram.com/mayaslowburn";

const DRAFT = {
  business_name: "Maya's Slow Burn",
  description: "Hand-poured soy candles",
  industry_id: "retail_goods",
  segment: "sole_prop" as const,
  country: "US",
  channels: ["social" as const, "in_person" as const],
  web_url: "https://instagram.com/mayaslowburn",
  expected_monthly_volume: { amount_minor: 200000, currency: "USD" },
};

async function expectNoAxeViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

function simulateIntake(api: MockApi): void {
  api.onMessage = () => {
    api.update({ status: "awaiting_confirmation", profile: DRAFT, profile_revision: 1 });
    api.push(
      {
        type: "agent.message",
        data: { message_id: "msg_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a60", text: "Thanks! Here's what I understood about your business." },
      },
      { type: "profile.drafted", data: { profile_revision: 1 } },
    );
    api.onMessage = undefined;
  };
}

async function startJourney(page: Page): Promise<void> {
  await page.goto("/");
  await page.getByTestId("start-description").fill(DESCRIPTION);
  await page.getByTestId("start-url").fill(HANDLE);
  await page.getByTestId("start-submit").click();
  await expect(page).toHaveURL(new RegExp(`/c/${CASE_ID}$`));
}

test("privacy notice (with automated-decision notice) is shown before the first input", async ({ page }) => {
  await installMockApi(page);
  await page.goto("/");
  const notice = page.getByTestId("privacy-notice");
  await expect(notice).toBeVisible();
  await expect(page.getByTestId("privacy-notice-automated")).toContainText("Automated decisions");
  const noticeFirst = await page.evaluate(() => {
    const n = document.querySelector('[data-testid="privacy-notice"]');
    const firstInput = document.querySelector("input, textarea, select");
    return Boolean(n && firstInput && n.compareDocumentPosition(firstInput) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  expect(noticeFirst).toBe(true);
  await expectNoAxeViolations(page);
});

test("start form validates without losing focus context", async ({ page }) => {
  await installMockApi(page);
  await page.goto("/");
  await page.getByTestId("start-submit").click();
  await expect(page.getByTestId("start-description-error")).toBeVisible();
  await expect(page.getByTestId("start-description")).toBeFocused();
  await expect(page.getByTestId("start-description")).toHaveAttribute("aria-invalid", "true");
});

test("J1: chat -> confirm -> claim -> checks -> T1 -> test payment -> live", async ({ page }) => {
  const api = await installMockApi(page);
  simulateIntake(api);
  await startJourney(page);

  // Focus moves to the conversation after the merchant starts.
  await expect(page.locator("#chat-heading")).toBeFocused();
  const merchantMessage = page.locator('[data-testid="chat-message"][data-role="merchant"]');
  await expect(merchantMessage).toContainText(HANDLE);
  const agentMessage = page.locator('[data-testid="chat-message"][data-role="agent"]');
  await expect(agentMessage).toHaveText(/Here's what I understood/);
  await expect(page.getByTestId("chat-log")).toHaveAttribute("role", "log");

  // Every mutating call carried an Idempotency-Key; the session token was never put in the URL.
  for (const r of api.requests.filter((req) => req.method === "POST")) {
    expect(r.headers["idempotency-key"]).toBeTruthy();
  }
  expect(page.url()).not.toContain("token");

  // Draft profile card.
  const profile = page.getByTestId("profile-card");
  await expect(profile.getByTestId("profile-field-business_name")).toContainText("Maya's Slow Burn");
  await expect(profile.getByTestId("profile-field-segment")).toContainText("sole proprietor");
  await expectNoAxeViolations(page);

  api.onConfirm = () => {
    api.update({
      status: "verifying",
      profile_confirmed_at: new Date().toISOString(),
      required_checks: ["identity", "sanctions", "web_presence", "tax_id"],
    });
    api.push(
      {
        type: "profile.confirmed",
        data: {
          profile_revision: 1,
          bundle_version: "1.0.0+abcdef012345",
          required_checks: ["identity", "sanctions", "web_presence", "tax_id"],
        },
      },
      { type: "check.started", data: { check: "identity" } },
      { type: "check.action_required", data: { check: "identity", action_url: "http://mock.test.invalid/persona/inquiry/1" } },
    );
  };
  await page.getByTestId("profile-confirm").click();
  await expect(page.getByTestId("checks-heading")).toBeFocused();
  await expect(page.getByTestId("check-identity")).toHaveAttribute("data-status", "action_required");
  await expect(page.getByTestId("check-action-identity")).toHaveAttribute(
    "href",
    "http://mock.test.invalid/persona/inquiry/1",
  );
  await expect(page.getByTestId("check-action-identity")).toHaveAttribute("rel", "noopener noreferrer");

  // Claim with email; the address is cleared from the field afterwards.
  await page.getByTestId("claim-email").fill("maya@example.test");
  await page.getByTestId("claim-submit").click();
  await expect(page.getByTestId("claim-status")).toHaveAttribute("data-claim-status", "claimed");

  // Checks complete, T1 decision, integration + payment link.
  api.update({
    status: "awaiting_payment",
    checks: ["identity", "sanctions", "web_presence", "tax_id"].map((check) => ({ check, status: "pass" as const })),
    decision: {
      tier: "T1_AUTO_APPROVE",
      template_id: "approved_t1",
      message: "You're approved. You can start taking payments now.",
      conditions: [],
      monthly_limit: { amount_minor: 1000000, currency: "USD" },
      decided_at: new Date().toISOString(),
      bundle_version: "1.0.0+abcdef012345",
    },
    integration: {
      primary: {
        id: "payment_links",
        name: "Payment links and QR",
        effort: "No code",
        time_to_live: "Minutes",
        description: "Share a link or QR code at your market stall.",
      },
      alternatives: [],
    },
  });
  api.push(
    { type: "check.completed", data: { check: "identity", status: "pass" } },
    { type: "check.completed", data: { check: "sanctions", status: "pass" } },
    { type: "check.completed", data: { check: "web_presence", status: "pass" } },
    { type: "check.completed", data: { check: "tax_id", status: "pass" } },
    {
      type: "case.decided",
      data: { tier: "T1_AUTO_APPROVE", template_id: "approved_t1", message: "You're approved. You can start taking payments now." },
    },
    { type: "integration.recommended", data: { primary_integration_id: "payment_links" } },
    {
      type: "payment.link_created",
      data: { approve_url: "http://mock.test.invalid/paypal/approve/1", amount: { amount_minor: 100, currency: "USD" } },
    },
  );

  for (const check of ["identity", "sanctions", "web_presence", "tax_id"]) {
    await expect(page.getByTestId(`check-${check}`)).toHaveAttribute("data-status", "pass");
  }
  await expect(page.getByTestId("decision")).toHaveAttribute("data-tier", "T1_AUTO_APPROVE");
  await expect(page.getByTestId("integration-primary")).toHaveAttribute("data-integration-id", "payment_links");
  const pay = page.getByTestId("send-test-payment");
  await expect(pay).toHaveAttribute("href", "http://mock.test.invalid/paypal/approve/1");
  await expect(pay).toHaveAttribute("target", "_blank");
  await expectNoAxeViolations(page);

  await page.context().route("http://mock.test.invalid/**", (route) =>
    route.fulfill({ status: 200, contentType: "text/plain", body: "sandbox approve page" }),
  );
  const popupPromise = page.waitForEvent("popup");
  await pay.click();
  const popup = await popupPromise;
  await popup.close();
  await expect(page.getByTestId("payment-waiting")).toContainText("Waiting");

  // Verified webhook -> payment.completed -> live with TTFT.
  api.update({ status: "live", ttft_seconds: 212, live_at: new Date().toISOString() });
  api.push(
    { type: "payment.completed", data: { amount: { amount_minor: 100, currency: "USD" } } },
    { type: "case.live", data: { ttft_seconds: 212 } },
  );
  await expect(page.getByTestId("live-banner")).toBeVisible();
  await expect(page.getByTestId("ttft")).toHaveAttribute("data-ttft-seconds", "212");
  await expect(page.getByTestId("ttft")).toContainText("3 min 32 s");
  await expect(page.getByTestId("payment-received")).toBeVisible();
  await expect(page.getByTestId("onboarding")).toHaveAttribute("data-case-status", "live");

  // Refresh: everything is rebuilt from the snapshot + stream replay.
  await page.reload();
  await expect(page.getByTestId("live-banner")).toBeVisible();
  await expect(agentMessage).toHaveText(/Here's what I understood/);
  await expect(page.getByTestId("check-tax_id")).toHaveAttribute("data-status", "pass");

  // The email never appears in any SSE or GET request, and the stream resumed with Last-Event-ID.
  const streamRequests = api.requests.filter((r) => r.path.endsWith("/events"));
  expect(streamRequests.some((r) => r.headers["last-event-id"])).toBe(true);
  expect(JSON.stringify(api.requests.filter((r) => !r.path.endsWith("/claim")))).not.toContain("maya@example.test");
});

test("resume link without a session in this tab explains how to continue", async ({ page }) => {
  await installMockApi(page);
  await page.goto(`/c/${CASE_ID}`);
  await expect(page.getByTestId("resume-missing")).toBeVisible();
  await expect(page.getByTestId("start-over")).toHaveAttribute("href", "/");
});

test("invalid case ids in the resume URL return 404", async ({ page }) => {
  const response = await page.goto("/c/not-a-case");
  expect(response?.status()).toBe(404);
});

test("pages are served with a strict CSP (nonce, no unsafe-inline scripts)", async ({ page }) => {
  const cspErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && /Content Security Policy/i.test(message.text())) cspErrors.push(message.text());
  });
  const response = await page.goto("/");
  await expect(page.getByTestId("start-submit")).toBeEnabled();
  expect(cspErrors).toEqual([]);
  const csp = response?.headers()["content-security-policy"] ?? "";
  expect(csp).toMatch(/script-src 'self' 'nonce-[^']+' 'strict-dynamic'/);
  expect(csp).not.toContain("unsafe-inline");
  expect(csp).toContain("connect-src 'self' http://api.test.invalid");
});
