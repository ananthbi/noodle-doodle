import { expect, type Locator, type Page } from "@playwright/test";

/**
 * Page object for the merchant onboarding app (apps/web). Selectors come from the stable data-testid contract in
 * apps/web/README.md; do not select by copy, which is template-driven and pending legal review.
 */
export class OnboardingPage {
  readonly notice: Locator;
  readonly description: Locator;
  readonly url: Locator;
  readonly submit: Locator;
  readonly agentMessages: Locator;
  readonly merchantMessages: Locator;
  readonly profileCard: Locator;
  readonly confirmButton: Locator;
  readonly claimEmail: Locator;
  readonly claimSubmit: Locator;
  readonly claimStatus: Locator;
  readonly decision: Locator;
  readonly primaryIntegration: Locator;
  readonly sendTestPayment: Locator;
  readonly liveBanner: Locator;
  readonly ttft: Locator;

  constructor(readonly page: Page) {
    this.notice = page.getByTestId("privacy-notice");
    this.description = page.getByTestId("start-description");
    this.url = page.getByTestId("start-url");
    this.submit = page.getByTestId("start-submit");
    this.agentMessages = page.locator('[data-testid="chat-message"][data-role="agent"]');
    this.merchantMessages = page.locator('[data-testid="chat-message"][data-role="merchant"]');
    this.profileCard = page.getByTestId("profile-card");
    this.confirmButton = page.getByTestId("profile-confirm");
    this.claimEmail = page.getByTestId("claim-email");
    this.claimSubmit = page.getByTestId("claim-submit");
    this.claimStatus = page.getByTestId("claim-status");
    this.decision = page.getByTestId("decision");
    this.primaryIntegration = page.getByTestId("integration-primary");
    this.sendTestPayment = page.getByTestId("send-test-payment");
    this.liveBanner = page.getByTestId("live-banner");
    this.ttft = page.getByTestId("ttft");
  }

  async open(): Promise<void> {
    await this.page.goto("/");
    await expect(this.notice).toBeVisible();
  }

  /** Starts a session and sends the first chat turn. Returns the case id from the resume URL. */
  async start(description: string, handle: string): Promise<string> {
    await this.description.fill(description);
    await this.url.fill(handle);
    await this.submit.click();
    await expect(this.page).toHaveURL(/\/c\/case_[0-9a-f-]+$/);
    const match = /\/c\/(case_[0-9a-f-]+)$/.exec(this.page.url());
    if (!match?.[1]) throw new Error(`no case id in ${this.page.url()}`);
    return match[1];
  }

  async waitForDraft(): Promise<void> {
    await expect(this.agentMessages.first()).toBeVisible();
    await expect(this.profileCard).toBeVisible();
    await expect(this.confirmButton).toBeEnabled();
  }

  profileField(field: string): Locator {
    return this.profileCard.getByTestId(`profile-field-${field}`);
  }

  async confirm(): Promise<void> {
    await this.confirmButton.click();
    await expect(this.profileCard).toHaveAttribute("data-confirmed", "true");
  }

  async claim(email: string): Promise<void> {
    await this.claimEmail.fill(email);
    await this.claimSubmit.click();
    await expect(this.claimStatus).toHaveAttribute("data-claim-status", /^(link_sent|claimed)$/);
  }

  check(name: string): Locator {
    return this.page.getByTestId(`check-${name}`);
  }

  checkAction(name: string): Locator {
    return this.page.getByTestId(`check-action-${name}`);
  }

  /** Clicks a link that opens in a new tab and returns the loaded popup. */
  async openPopup(link: Locator): Promise<Page> {
    const popupPromise = this.page.waitForEvent("popup");
    await link.click();
    const popup = await popupPromise;
    await popup.waitForLoadState("domcontentloaded");
    return popup;
  }

  async ttftSeconds(): Promise<number> {
    const raw = await this.ttft.getAttribute("data-ttft-seconds");
    return Number(raw);
  }
}
