import { expect, type Page } from "@playwright/test";

/**
 * Hosted vendor pages served by the mock vendor server (onboardkit_providers.mockserver, :8900). Completing them makes
 * the mockserver fire a signed webhook to the api (Persona-Signature / Standard Webhooks), exactly like the sandboxes.
 */
export class MockPersonaPage {
  constructor(readonly page: Page) {}

  async expectLoaded(): Promise<void> {
    await expect(this.page).toHaveURL(/\/persona\/verify\?inquiry-id=/);
  }

  /** Finishes the hosted identity flow; the mockserver then sends `inquiry.approved` to /v1/webhooks/persona. */
  async finish(outcome: "approved" | "declined" | "needs_review" = "approved"): Promise<void> {
    await this.page.locator(`a[href*="/complete?outcome=${outcome}"]`).click();
    await expect(this.page).toHaveURL(new RegExp(`/complete\\?outcome=${outcome}`));
    await expect(this.page.locator("body")).toContainText("submitted");
  }
}

export class MockPayPalCheckoutPage {
  constructor(readonly page: Page) {}

  async expectLoaded(): Promise<void> {
    await expect(this.page).toHaveURL(/\/paypal\/checkoutnow\?token=/);
  }

  /** Approves the sandbox order; the mockserver then sends PAYMENT.CAPTURE.COMPLETED to /v1/webhooks/paypal. */
  async approve(): Promise<void> {
    await this.page.locator("a#approve").click();
    await expect(this.page).toHaveURL(/\/paypal\/checkoutnow\/[^/]+\/approve$/);
    await expect(this.page.locator("body")).toContainText("approved");
  }
}
