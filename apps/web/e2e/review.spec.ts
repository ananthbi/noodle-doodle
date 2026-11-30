/**
 * Reviewer console (M2, J3 + J9 analyst side) through the web app with the reviewer API stubbed. Covers the
 * dev-only sign-in, queue filters in the URL, the evidence pack with an inert injected excerpt, keyboard-only
 * assignment and decision, the 422 decision_outside_policy and 409 four_eyes_conflict problems, and axe scans.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { APPEAL_CASE_ID, INJECTED_URL, REVIEW_CASE_ID, SENIOR } from "../src/testing/reviewFixtures";
import { installReviewMockApi } from "./reviewMockApi";

async function expectNoAxeViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

async function signIn(page: Page, subject: string, role: "analyst" | "senior_analyst"): Promise<void> {
  await expect(page.getByTestId("dev-signin-warning")).toBeVisible();
  await page.getByTestId("dev-signin-subject").fill(subject);
  await page.getByTestId(`dev-signin-role-${role}`).check();
  await page.getByTestId("dev-signin-submit").click();
  await expect(page.getByTestId("staff-identity")).toHaveAttribute("data-subject", subject);
}

test("J3: analyst sees the injected text inert, is refused outside the pinned policy, then approves at T2", async ({ page }) => {
  const api = await installReviewMockApi(page);
  const dialogs: string[] = [];
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.message());
    void dialog.dismiss();
  });

  await page.goto("/review");
  await signIn(page, "idp|analyst-0001", "analyst");
  await expectNoAxeViolations(page);

  // Queue: SLA, age and the injection chip; filters persist in the URL across a refresh.
  const row = page.getByTestId("queue-row").filter({ has: page.getByTestId("queue-row-injection") });
  await expect(row).toHaveAttribute("data-case-id", REVIEW_CASE_ID);
  await expect(row.getByTestId("queue-row-age")).toHaveText("3 h 12 min");
  await page.getByTestId("filter-industry").selectOption("cbd_nutraceutical");
  await page.getByTestId("filter-apply").click();
  await expect(page).toHaveURL(/industry=cbd_nutraceutical/);
  await page.reload();
  await expect(page.getByTestId("filter-industry")).toHaveValue("cbd_nutraceutical");
  expect(api.requests.some((r) => r.path === "/v1/review/cases" && r.headers["authorization"]?.startsWith("Bearer "))).toBe(true);

  await page.getByTestId("queue-row").first().getByTestId("queue-row-link").click();
  await expect(page.getByTestId("review-case-title")).toBeFocused();

  // Evidence pack: excerpt fenced and inert; the URL is plain text, not a link.
  const excerpt = page.getByTestId("evidence-signal-excerpt");
  await expect(excerpt).toHaveAttribute("data-trust", "untrusted");
  await expect(page.getByTestId("evidence-signal-excerpt-body")).toContainText('<script>alert("x")</script>');
  await expect(page.getByTestId("evidence-signal-excerpt-source")).toHaveText(INJECTED_URL);
  await expect(page.locator(`a[href="${INJECTED_URL}"]`)).toHaveCount(0);
  await expect(page.getByTestId("signal-injection-note")).toBeVisible();
  await expect(page.getByTestId("advisory-label")).toHaveText("Advisory");
  await expect(page.getByTestId("evidence-policy-version")).toHaveText("1.2.0+aaaaaaaaaaaa");
  expect(dialogs).toEqual([]);
  await expectNoAxeViolations(page);

  // Decide only after assigning to self (keyboard only).
  await expect(page.getByTestId("decision-unavailable-assign")).toBeVisible();
  await page.getByTestId("assign-me").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("assignment")).toHaveAttribute("data-assigned-to-me", "true");
  expect(api.requests.find((r) => r.path.endsWith("/assign"))?.body).toMatchObject({ assignee: "me", expected_assignee: null });

  await page.getByTestId("decision-outcome-approve").check();
  await page.getByTestId("decision-reason").selectOption("documents_satisfactory");
  await page.getByTestId("decision-review").click();
  await expect(page.getByTestId("decision-confirm-step")).toBeVisible();
  await page.getByTestId("decision-confirm").click();
  const problem = page.getByTestId("decision-problem");
  await expect(problem).toHaveAttribute("data-problem-code", "decision_outside_policy");
  await expect(problem).toBeFocused();
  await expect(page.getByTestId("decision-problem-errors")).toContainText("/reason_code");

  // Client-side bound: a limit above the pinned T2 maximum is caught before sending.
  await page.getByTestId("decision-back").click();
  await page.getByTestId("decision-reason").selectOption("verified_low_risk");
  await page.getByTestId("decision-limit-input").fill("20000");
  await page.getByTestId("decision-review").click();
  await expect(page.getByTestId("decision-error-summary")).toBeFocused();
  await page.getByTestId("decision-limit-input").fill("5000");
  await page.getByTestId("decision-condition-payout_hold").check();
  await page.getByTestId("decision-review").click();
  await expect(page.getByTestId("decision-confirm-limit")).toHaveText("$5,000.00");
  await page.getByTestId("decision-confirm").click();
  await expect(page.getByTestId("decision-result")).toBeFocused();
  await expect(page.getByTestId("review-case-closed")).toBeVisible();

  const decision = api.requests.filter((r) => r.path.endsWith("/decision")).at(-1)!;
  expect(decision.body).toEqual({
    outcome: "approve",
    review_item_id: expect.stringMatching(/^rvw_/),
    tier: "T2_CONDITIONAL",
    reason_code: "verified_low_risk",
    monthly_limit: { amount_minor: 500_000, currency: "USD" },
    additional_condition_codes: ["payout_hold"],
  });
  const keys = api.requests.filter((r) => r.path.endsWith("/decision")).map((r) => r.headers["idempotency-key"]);
  expect(new Set(keys).size).toBe(keys.length);
});

test("J9: an analyst can't decide an appeal; a senior who made the original decision is refused", async ({ page }) => {
  const api = await installReviewMockApi(page);
  api.originalDeciders.add(SENIOR);

  await page.goto(`/review/cases/${APPEAL_CASE_ID}`);
  await signIn(page, "idp|analyst-0001", "analyst");
  await expect(page.getByTestId("review-case-header")).toHaveAttribute("data-kind", "appeal");
  await expect(page.getByTestId("appeal-statement-text")).toHaveAttribute("data-trust", "untrusted");
  await expect(page.getByTestId("decision-unavailable-role")).toBeVisible();

  await page.getByTestId("staff-signout").click();
  await signIn(page, SENIOR, "senior_analyst");
  await page.getByTestId("assign-me").click();
  await expect(page.getByTestId("assignment")).toHaveAttribute("data-assigned-to-me", "true");
  await page.getByTestId("decision-outcome-uphold").check();
  await page.getByTestId("decision-reason").selectOption("sanctions_match_confirmed");
  await page.getByTestId("decision-note").fill("Synthetic: strong match confirmed against the listed entity.");
  await page.getByTestId("decision-review").click();
  await page.getByTestId("decision-confirm").click();
  await expect(page.getByTestId("decision-problem")).toHaveAttribute("data-problem-code", "four_eyes_conflict");
  await expectNoAxeViolations(page);
});

test("the dev sign-in requires a subject without @ and no token is put in the URL", async ({ page }) => {
  await installReviewMockApi(page);
  await page.goto("/review");
  await page.getByTestId("dev-signin-subject").fill("someone@example.com");
  await page.getByTestId("dev-signin-submit").click();
  await expect(page.getByTestId("dev-signin-error")).toBeVisible();
  await signIn(page, "idp|analyst-0001", "analyst");
  expect(page.url()).not.toContain("token");
  const stored = await page.evaluate(() => [window.localStorage.length, window.sessionStorage.getItem("onboardkit.staff")]);
  expect(stored[0]).toBe(0);
  expect(typeof stored[1]).toBe("string");
});
