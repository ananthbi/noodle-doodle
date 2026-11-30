import { describe, expect, it } from "vitest";
import { j3Pack, j9AppealPack, SIGNAL_ID } from "@/testing/reviewFixtures";
import {
  DEFAULT_FILTERS,
  collectEvidenceRefs,
  evidenceAnchorId,
  filtersFromSearch,
  filtersToQuery,
  filtersToSearch,
  formatAge,
  humanizeCode,
  isItemOpen,
  problemMessageKey,
  revealHiddenChars,
  validateApproval,
  validateNote,
} from "./review";

describe("queue filters <-> URL", () => {
  it("round-trips every filter", () => {
    const filters = {
      ...DEFAULT_FILTERS,
      kind: "appeal" as const,
      industry: "travel_ticketing",
      country: "CA",
      assignee: "idp|senior-0002",
      slaState: "breached" as const,
      minAgeHours: 4,
      maxAgeHours: 48,
      sort: "opened_at" as const,
      cursor: "opaque-cursor_1",
    };
    expect(filtersFromSearch(filtersToSearch(filters))).toEqual(filters);
  });

  it("omits defaults from the URL", () => {
    expect(filtersToSearch(DEFAULT_FILTERS).toString()).toBe("");
  });

  it("drops invalid values instead of sending them to the API", () => {
    const parsed = filtersFromSearch(
      new URLSearchParams({
        kind: "everything",
        industry: "DROP TABLE",
        country: "usa",
        assignee: "someone@example.com",
        sla_state: "late",
        min_age_hours: "-1",
        max_age_hours: "99999",
        sort: "random",
        cursor: "x".repeat(600),
      }),
    );
    expect(parsed).toEqual(DEFAULT_FILTERS);
  });

  it("normalises a lowercase country", () => {
    expect(filtersFromSearch(new URLSearchParams({ country: "us" })).country).toBe("US");
  });

  it("builds the typed query with the page size", () => {
    const query = filtersToQuery({ ...DEFAULT_FILTERS, industry: "cbd_nutraceutical", minAgeHours: 0 }, 10);
    expect(query).toEqual({ limit: 10, sort: "due_at", assignee: "any", industry: "cbd_nutraceutical", min_age_hours: 0 });
  });
});

describe("formatting", () => {
  it("formats SLA age in minutes, hours and days", () => {
    expect(formatAge(59)).toBe("0 min");
    expect(formatAge(45 * 60)).toBe("45 min");
    expect(formatAge(3 * 3600 + 12 * 60)).toBe("3 h 12 min");
    expect(formatAge(2 * 86400 + 4 * 3600)).toBe("2 d 4 h");
    expect(formatAge(-5)).toBe("0 min");
  });

  it("humanizes codes and builds DOM-safe evidence anchors", () => {
    expect(humanizeCode("prompt_injection_suspected")).toBe("Prompt injection suspected");
    expect(evidenceAnchorId(`signal:${SIGNAL_ID}`)).toMatch(/^ev-signal-sig_[A-Za-z0-9_-]+$/);
    expect(evidenceAnchorId("risk:industry:travel.ticketing")).toBe("ev-risk-industry-travel-ticketing");
  });
});

describe("revealHiddenChars", () => {
  it("makes bidi overrides, zero-width and control characters visible", () => {
    expect(revealHiddenChars("pay\u202eevil\u202c")).toBe("pay[U+202E]evil[U+202C]");
    expect(revealHiddenChars("a\u200bb\ufeffc\u0007")).toBe("a[U+200B]b[U+FEFF]c[U+0007]");
  });

  it("keeps ordinary text, newlines, tabs and markup characters as-is", () => {
    const text = 'line 1\n\tline 2 <script>alert("x")</script> café';
    expect(revealHiddenChars(text)).toBe(text);
  });
});

describe("validateApproval (pinned bounds)", () => {
  const options = j3Pack().approval_options!;
  const reasons = options.reason_codes.approve;

  it("accepts a reason from the pinned list and defaults the limit to the maximum", () => {
    const { errors, payload } = validateApproval(
      { reasonCode: "verified_low_risk", limitMajor: "", additionalConditions: [] },
      options,
      reasons,
    );
    expect(errors).toEqual([]);
    expect(payload).toEqual({ reason_code: "verified_low_risk" });
  });

  it("converts a lower limit to minor units and keeps allowed extra conditions", () => {
    const { payload } = validateApproval(
      { reasonCode: "verified_low_risk", limitMajor: "2500.50", additionalConditions: ["payout_hold"] },
      options,
      reasons,
    );
    expect(payload).toEqual({
      reason_code: "verified_low_risk",
      monthly_limit: { amount_minor: 250_050, currency: "USD" },
      additional_condition_codes: ["payout_hold"],
    });
  });

  it("rejects a limit above the pinned T2 maximum, bad formats, foreign reasons and conditions", () => {
    const over = validateApproval({ reasonCode: "verified_low_risk", limitMajor: "10000.01", additionalConditions: [] }, options, reasons);
    expect(over.errors.map((e) => e.key)).toEqual(["review.form.errorLimitMax"]);
    expect(over.payload).toBeNull();

    for (const bad of ["abc", "-5", "1e6", "0", "12.345"]) {
      const result = validateApproval({ reasonCode: "verified_low_risk", limitMajor: bad, additionalConditions: [] }, options, reasons);
      expect(result.errors.map((e) => e.field)).toEqual(["limit"]);
    }

    const foreign = validateApproval(
      { reasonCode: "prohibited_product", limitMajor: "", additionalConditions: ["not_in_bundle"] },
      options,
      reasons,
    );
    expect(foreign.errors.map((e) => e.field).sort()).toEqual(["conditions", "reason"]);
  });

  it("accepts exactly the maximum", () => {
    const { errors } = validateApproval({ reasonCode: "verified_low_risk", limitMajor: "10000", additionalConditions: [] }, options, reasons);
    expect(errors).toEqual([]);
  });
});

describe("validateNote", () => {
  it("requires a note when asked and caps its length", () => {
    expect(validateNote("   ", true)).toBe("review.form.errorNoteRequired");
    expect(validateNote("", false)).toBeNull();
    expect(validateNote("x".repeat(2001), false)).toBe("review.form.errorNoteTooLong");
    expect(validateNote("Synthetic note.", true)).toBeNull();
  });
});

describe("pack helpers", () => {
  it("knows whether the item is still open for review and appeal items", () => {
    expect(isItemOpen(j3Pack())).toBe(true);
    expect(isItemOpen(j3Pack({ case: { ...j3Pack().case, status: "awaiting_payment" } }))).toBe(false);
    expect(isItemOpen(j9AppealPack())).toBe(true);
    const decided = j9AppealPack();
    expect(isItemOpen({ ...decided, appeal: { ...decided.appeal!, status: "decided" } })).toBe(false);
  });

  it("collects every evidence ref so citations can be resolved", () => {
    const refs = collectEvidenceRefs(j3Pack());
    expect(refs.has(`signal:${SIGNAL_ID}`)).toBe(true);
    expect(refs.has("check:sanctions")).toBe(true);
    expect(refs.has("policy:bundle")).toBe(true);
    expect(refs.has("check:missing_ref")).toBe(false);
    expect(collectEvidenceRefs(j9AppealPack()).has("appeal:aps_0193b000-0000-7000-8000-000000000041")).toBe(true);
  });
});

describe("problemMessageKey", () => {
  it("maps the M2 problem codes and falls back to generic copy", () => {
    expect(problemMessageKey("decision_outside_policy")).toBe("review.problem.decision_outside_policy");
    expect(problemMessageKey("four_eyes_conflict")).toBe("review.problem.four_eyes_conflict");
    expect(problemMessageKey("review_assignment_conflict")).toBe("review.problem.review_assignment_conflict");
    expect(problemMessageKey("pinned_bundle_unavailable")).toBe("review.problem.pinned_bundle_unavailable");
    expect(problemMessageKey("something_new")).toBe("review.problem.generic");
  });
});
