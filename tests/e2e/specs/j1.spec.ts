/**
 * J1 end to end (M1 exit criterion) against the compose stack, default tenant, offline LLM, mock vendors:
 *
 *   chat (candle maker + instagram.com/mayaslowburn) -> draft profile -> confirm -> claim email
 *   -> identity via the hosted mock Persona flow (signed webhook) -> sanctions, web_presence, tax_id
 *   -> policy T1 -> payment link recommended -> "Send test payment" (mock PayPal approve -> signed webhook)
 *   -> LIVE with TTFT shown.
 *
 * Also asserts, where it is feasible from the browser: no PII sentinel in the browser console, the session token
 * never appears in a URL, and the mockserver actually delivered both signed webhooks with a 2xx from the api.
 * Service-log PII and the audit-chain verify run as separate steps in .github/workflows/e2e.yml.
 */
import { expect, test, type ConsoleMessage, type Request } from "@playwright/test";
import { MockPayPalCheckoutPage, MockPersonaPage } from "../pages/MockVendorPages";
import { OnboardingPage } from "../pages/OnboardingPage";
import { API_URL, MOCK_VENDOR_URL } from "../support/env";
import { J1_DESCRIPTION, J1_EMAIL, J1_HANDLE, J1_REQUIRED_CHECKS, PII_SENTINELS } from "../support/j1";

interface Delivery {
  vendor: string;
  event_type: string;
  status_code: number | null;
  attempts: number;
}

async function mockDeliveries(): Promise<Delivery[]> {
  const res = await fetch(`${MOCK_VENDOR_URL}/_mock/deliveries`);
  expect(res.ok).toBe(true);
  return (await res.json()) as Delivery[];
}

test("J1: US sole-prop candle maker goes from chat to LIVE with TTFT", async ({ page }) => {
  const consoleLines: string[] = [];
  const requestUrls: string[] = [];
  const onConsole = (m: ConsoleMessage): void => {
    consoleLines.push(m.text());
  };
  const onRequest = (r: Request): void => {
    requestUrls.push(r.url());
  };
  page.context().on("console", onConsole);
  page.context().on("request", onRequest);

  const app = new OnboardingPage(page);

  // 1. Notice, then start: anonymous session + first chat turn.
  await app.open();
  const caseId = await app.start(J1_DESCRIPTION, J1_HANDLE);
  await expect(app.merchantMessages.first()).toContainText(J1_HANDLE);

  // 2. Draft profile from the offline intake agent (fixture site for the handle).
  await app.waitForDraft();
  await expect(app.profileField("industry_id")).toContainText(/retail|Retail/);
  await expect(app.profileField("segment")).toContainText(/sole/i);
  await expect(app.profileField("country")).toContainText(/US|United States/);

  // 3. Confirm, then claim with a synthetic email (M1 stub: claimed immediately in local/test).
  await app.confirm();
  await app.claim(J1_EMAIL);
  // The address never stays on the page: the field is cleared or the form is gone once claimed.
  if ((await app.claimEmail.count()) > 0) await expect(app.claimEmail).toHaveValue("");

  // 4. Identity needs the merchant: open the hosted mock Persona flow and approve it.
  await expect(app.check("identity")).toHaveAttribute("data-status", "action_required", { timeout: 60_000 });
  const personaPopup = await app.openPopup(app.checkAction("identity"));
  const persona = new MockPersonaPage(personaPopup);
  await persona.expectLoaded();
  await persona.finish("approved");
  await personaPopup.close();

  // 5. Every required check passes.
  for (const name of J1_REQUIRED_CHECKS) {
    await expect(app.check(name), `check ${name}`).toHaveAttribute("data-status", "pass", { timeout: 90_000 });
  }

  // 6. Policy says T1; a payment link integration is recommended.
  await expect(app.decision).toHaveAttribute("data-tier", "T1_AUTO_APPROVE", { timeout: 60_000 });
  await expect(app.page.getByTestId("decision-message")).not.toBeEmpty();
  await expect(app.primaryIntegration).toHaveAttribute("data-integration-id", /payment_link/);

  // 7. Send a test payment: mock PayPal approve page -> signed PAYMENT.CAPTURE.COMPLETED webhook.
  await expect(app.sendTestPayment).toBeVisible({ timeout: 60_000 });
  const paypalPopup = await app.openPopup(app.sendTestPayment);
  const paypal = new MockPayPalCheckoutPage(paypalPopup);
  await paypal.expectLoaded();
  await paypal.approve();
  await paypalPopup.close();

  // 8. LIVE, with time-to-first-transaction recorded and shown.
  await expect(app.liveBanner).toBeVisible({ timeout: 90_000 });
  await expect(app.ttft).toBeVisible();
  const ttft = await app.ttftSeconds();
  expect(Number.isFinite(ttft)).toBe(true);
  expect(ttft).toBeGreaterThanOrEqual(0);

  // 9. Both vendor webhooks were delivered, verified and accepted by the api.
  const deliveries = await mockDeliveries();
  for (const vendor of ["persona", "paypal"]) {
    const accepted = deliveries.filter(
      (d) => d.vendor === vendor && typeof d.status_code === "number" && d.status_code >= 200 && d.status_code < 300,
    );
    expect(accepted.length, `${vendor} webhook accepted`).toBeGreaterThan(0);
  }

  // 10. The case view agrees (read through the api with the tab's session token).
  const token = await page.evaluate((id) => {
    // apps/web/src/lib/session.ts: sessionStorage["onboardkit.session.<case_id>"] = {token, expiresAt}
    const raw = sessionStorage.getItem(`onboardkit.session.${id}`);
    if (!raw) return null;
    try {
      return (JSON.parse(raw) as { token?: string }).token ?? null;
    } catch {
      return null;
    }
  }, caseId);
  expect(token, "session token in sessionStorage").toBeTruthy();
  if (token) {
    const res = await fetch(`${API_URL}/v1/cases/${caseId}`, { headers: { Authorization: `Bearer ${token}` } });
    expect(res.status).toBe(200);
    const view = (await res.json()) as { status: string; decision?: { tier?: string } };
    expect(view.status).toBe("live");
    expect(view.decision?.tier).toBe("T1_AUTO_APPROVE");
    // The token must never travel in a URL (query string or path).
    expect(requestUrls.filter((u) => u.includes(token))).toEqual([]);
  }

  // 11. No PII sentinel leaked to the browser console.
  const leaks = consoleLines.filter((line) => PII_SENTINELS.some((s) => line.includes(s)));
  expect(leaks).toEqual([]);
  // The claim email is not kept in the page or in the URL.
  expect(page.url()).not.toContain(J1_EMAIL);
  await expect(page.locator("body")).not.toContainText(J1_EMAIL);
});
