/**
 * M2 merchant views (J4 conditions, J5 waitlist, J9 decline + appeal) through the web app with the API stubbed.
 * Each test starts a session the J1 way, then simulates the worker by pushing events and updating the snapshot.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { APPEAL_ID, merchantAppeal } from "../src/testing/reviewFixtures";
import { CASE_ID, installMockApi } from "./mockApi";

async function expectNoAxeViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

const PROFILE = {
  business_name: "Synthetic Test Co",
  description: "Synthetic business",
  industry_id: "travel_ticketing",
  segment: "smb" as const,
  country: "US",
  channels: ["website" as const],
  web_url: "https://synthetic.test",
  expected_monthly_volume: { amount_minor: 500000, currency: "USD" },
};

async function start(page: Page) {
  const api = await installMockApi(page);
  await page.goto("/");
  await page.getByTestId("start-description").fill("We run guided tours (synthetic).");
  await page.getByTestId("start-submit").click();
  await expect(page).toHaveURL(new RegExp(`/c/${CASE_ID}$`));
  return api;
}

test("J4: T2 decision shows reserve and payout-hold conditions in plain language", async ({ page }) => {
  const api = await start(page);
  api.update({
    status: "verifying",
    profile: PROFILE,
    profile_revision: 1,
    profile_confirmed_at: "2026-11-30T10:00:00Z",
    decision: {
      tier: "T2_CONDITIONAL",
      template_id: "decision.t2_conditional",
      message: "You're approved with a few conditions.",
      monthly_limit: { amount_minor: 1_000_000, currency: "USD" },
      conditions: [
        { code: "rolling_reserve", text: "10% of each payment is held for 90 days." },
        { code: "payout_hold", text: "Payouts are held for 7 days." },
      ],
      decided_at: "2026-11-30T10:05:00Z",
      bundle_version: "1.2.0+aaaaaaaaaaaa",
    },
  });
  api.push({ type: "case.decided", data: { tier: "T2_CONDITIONAL", template_id: "decision.t2_conditional", message: "You're approved with a few conditions." } });
  await expect(page.getByTestId("decision")).toHaveAttribute("data-tier", "T2_CONDITIONAL");
  await expect(page.locator('[data-testid="decision-condition"][data-code="rolling_reserve"]')).toContainText("90 days");
  await expect(page.getByTestId("decision-condition-help")).toHaveCount(2);
  await expectNoAxeViolations(page);
});

test("J5: waitlist shows the template message and what happens next", async ({ page }) => {
  const api = await start(page);
  api.update({ status: "waitlisted" });
  api.push({ type: "case.waitlisted", data: { template_id: "waitlist.unsupported_country", message: "We don't support the United Kingdom yet." } });
  await expect(page.getByTestId("status-waitlisted-message")).toHaveText("We don't support the United Kingdom yet.");
  await expect(page.getByTestId("status-waitlisted-next")).toBeVisible();
  await expect(page.getByTestId("onboarding")).toHaveAttribute("data-case-status", "waitlisted");
  await expectNoAxeViolations(page);
});

test("J9: decline opens an appeal; claim first, add a statement, then see the outcome (survives refresh)", async ({ page }) => {
  const api = await start(page);
  api.update({
    status: "declined",
    profile: PROFILE,
    profile_revision: 1,
    profile_confirmed_at: "2026-11-30T10:00:00Z",
    decision: {
      tier: "DECLINE",
      template_id: "decision.declined_legal",
      message: "We can't open an account right now because of a legal requirement.",
      conditions: [],
      decided_at: "2026-11-30T10:05:00Z",
      bundle_version: "1.2.0+aaaaaaaaaaaa",
    },
    appeal: merchantAppeal({ can_submit: false }),
  });
  api.push(
    { type: "case.decided", data: { tier: "DECLINE", template_id: "decision.declined_legal", message: "We can't open an account right now because of a legal requirement." } },
    { type: "appeal.opened", data: { appeal_id: APPEAL_ID, due_at: "2026-12-07T09:00:00Z" } },
  );

  const panel = page.getByTestId("appeal-panel");
  await expect(panel).toHaveAttribute("data-appeal-status", "open");
  await expect(page.getByTestId("appeal-claim-prompt")).toBeVisible();
  await expect(page.getByTestId("appeal-form")).toHaveCount(0);

  // Claim first: the prompt moves focus to the claim email field.
  await page.getByTestId("appeal-claim-button").click();
  await expect(page.getByTestId("claim-email")).toBeFocused();
  await page.getByTestId("claim-email").fill("merchant@example.test");
  await page.getByTestId("claim-submit").click();
  await expect(page.getByTestId("claim-status")).toHaveAttribute("data-claim-status", "claimed");

  await page.getByTestId("appeal-statement").fill("We are a different company from the listed entity (synthetic).");
  await page.getByTestId("appeal-submit").click();
  await expect(page.getByTestId("appeal-status")).toContainText("Thanks");
  await expect(page.getByTestId("appeal-statements")).toHaveAttribute("data-submitted", "1");
  await expect(page.getByTestId("appeal-statement")).toHaveValue("");
  const appealPost = api.requests.find((r) => r.path.endsWith("/appeal"));
  expect(appealPost?.headers["idempotency-key"]).toBeTruthy();
  await expectNoAxeViolations(page);

  // The statement text is not persisted client-side.
  const persisted = await page.evaluate(() => JSON.stringify({ ...window.sessionStorage }) + JSON.stringify({ ...window.localStorage }));
  expect(persisted).not.toContain("different company");

  // An analyst upholds the decline; the state survives a refresh.
  api.update({ appeal: merchantAppeal({ status: "decided", outcome: "upheld", can_submit: false, statements_submitted: 1, template_id: "appeal.upheld", message: "After review, the decision stays the same." }) });
  api.push({ type: "appeal.decided", data: { appeal_id: APPEAL_ID, outcome: "upheld", template_id: "appeal.upheld", message: "After review, the decision stays the same." } });
  await expect(page.getByTestId("appeal-outcome")).toHaveAttribute("data-outcome", "upheld");
  await page.reload();
  await expect(page.getByTestId("appeal-outcome")).toHaveAttribute("data-outcome", "upheld");
  await expect(page.getByTestId("appeal-message")).toHaveText("After review, the decision stays the same.");
});
