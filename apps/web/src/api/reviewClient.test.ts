import { describe, expect, it, vi } from "vitest";
import { j3Pack, merchantAppeal, queuePage, REVIEW_CASE_ID, REVIEW_ITEM_ID } from "@/testing/reviewFixtures";
import { ApiError, createApiClient, createReviewClient, toApiError } from "./client";

const BASE = "http://api.test.invalid";
const KEY = "idem-key-0000000000000001";

function jsonResponse(status: number, body: unknown, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": contentType } });
}

function recordingFetch(response: () => Response) {
  const calls: Request[] = [];
  const impl = vi.fn(async (input: Request | string | URL, init?: RequestInit) => {
    calls.push(input instanceof Request ? input : new Request(input, init));
    return response();
  });
  return { impl: impl as unknown as typeof fetch, calls };
}

describe("createReviewClient", () => {
  it("lists the queue with the staff bearer and the filters as query parameters", async () => {
    const { impl, calls } = recordingFetch(() => jsonResponse(200, queuePage()));
    const client = createReviewClient(BASE, () => "staff-token", impl);
    const page = await client.listReviewQueue({ industry: "cbd_nutraceutical", assignee: "me", min_age_hours: 4, limit: 25 });
    expect(page.items).toHaveLength(1);
    const req = calls[0]!;
    const url = new URL(req.url);
    expect(url.pathname).toBe("/v1/review/cases");
    expect(url.searchParams.get("industry")).toBe("cbd_nutraceutical");
    expect(url.searchParams.get("assignee")).toBe("me");
    expect(url.searchParams.get("min_age_hours")).toBe("4");
    expect(req.headers.get("Authorization")).toBe("Bearer staff-token");
  });

  it("fails with 401 unauthenticated without calling the API when there is no token", async () => {
    const { impl } = recordingFetch(() => jsonResponse(200, j3Pack()));
    const client = createReviewClient(BASE, () => null, impl);
    await expect(client.getReviewCase(REVIEW_CASE_ID)).rejects.toMatchObject({ status: 401, code: "unauthenticated" });
    expect(impl).not.toHaveBeenCalled();
  });

  it("posts assignments with Idempotency-Key and expected_assignee", async () => {
    const { impl, calls } = recordingFetch(() =>
      jsonResponse(200, { review_item_id: REVIEW_ITEM_ID, assignee: "idp|analyst-0001", assigned_to_me: true }),
    );
    const client = createReviewClient(BASE, () => "t", impl);
    const res = await client.assign(REVIEW_CASE_ID, { review_item_id: REVIEW_ITEM_ID, assignee: "me", expected_assignee: null }, KEY);
    expect(res.assigned_to_me).toBe(true);
    const req = calls[0]!;
    expect(new URL(req.url).pathname).toBe(`/v1/review/cases/${REVIEW_CASE_ID}/assign`);
    expect(req.headers.get("Idempotency-Key")).toBe(KEY);
    expect(await req.json()).toEqual({ review_item_id: REVIEW_ITEM_ID, assignee: "me", expected_assignee: null });
  });

  it("surfaces 422 decision_outside_policy with its field errors", async () => {
    const { impl } = recordingFetch(() =>
      jsonResponse(
        422,
        {
          type: "https://onboardkit.example/problems/decision_outside_policy",
          title: "Decision outside policy",
          status: 422,
          code: "decision_outside_policy",
          trace_id: "0".repeat(32),
          errors: [{ pointer: "/monthly_limit/amount_minor", detail: "exceeds pinned T2 limit" }, { bogus: true }],
        },
        "application/problem+json",
      ),
    );
    const client = createReviewClient(BASE, () => "t", impl);
    const error = await client
      .decide(
        REVIEW_CASE_ID,
        {
          outcome: "approve",
          review_item_id: REVIEW_ITEM_ID,
          tier: "T2_CONDITIONAL",
          reason_code: "verified_low_risk",
          monthly_limit: { amount_minor: 99_999_999, currency: "USD" },
        },
        KEY,
      )
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 422, code: "decision_outside_policy", traceId: "0".repeat(32) });
    expect((error as ApiError).errors).toEqual([
      { pointer: "/monthly_limit/amount_minor", detail: "exceeds pinned T2 limit" },
    ]);
  });

  it("returns the 202 four-eyes proposal result as data", async () => {
    const { impl } = recordingFetch(() =>
      jsonResponse(202, {
        status: "awaiting_second_approval",
        review_item_id: REVIEW_ITEM_ID,
        decision_id: null,
        proposal_id: "adc_0193b000-0000-7000-8000-000000000051",
        case_status: "in_review",
      }),
    );
    const client = createReviewClient(BASE, () => "t", impl);
    const res = await client.decide(
      REVIEW_CASE_ID,
      { outcome: "decline", review_item_id: REVIEW_ITEM_ID, reason_code: "prohibited_product", note: "synthetic" },
      KEY,
    );
    expect(res.status).toBe("awaiting_second_approval");
  });

  it("maps the senior analyst's own-decision refusal to its problem code", async () => {
    const { impl, calls } = recordingFetch(() =>
      jsonResponse(409, { type: "about:blank", title: "x", status: 409, code: "four_eyes_conflict" }),
    );
    const client = createReviewClient(BASE, () => "t", impl);
    await expect(
      client.decideAppeal(
        REVIEW_CASE_ID,
        { outcome: "uphold", appeal_id: "apl_0193b000-0000-7000-8000-000000000009", reason_code: "x_y", note: "n" },
        KEY,
      ),
    ).rejects.toMatchObject({ status: 409, code: "four_eyes_conflict" });
    expect(new URL(calls[0]!.url).pathname).toBe(`/v1/review/cases/${REVIEW_CASE_ID}/appeal/decision`);
  });

  it("turns a transport failure into network_error", async () => {
    const impl = vi.fn(async () => {
      throw new TypeError("offline");
    }) as unknown as typeof fetch;
    const client = createReviewClient(BASE, () => "t", impl);
    await expect(client.listReviewQueue({})).rejects.toMatchObject({ status: 0, code: "network_error" });
  });
});

describe("createApiClient.submitAppeal", () => {
  it("posts the statement with the merchant bearer and Idempotency-Key", async () => {
    const accepted = { appeal: merchantAppeal({ statements_submitted: 1 }), event_cursor: "12" };
    const { impl, calls } = recordingFetch(() => jsonResponse(202, accepted));
    const api = createApiClient(BASE, impl);
    const res = await api.submitAppeal(REVIEW_CASE_ID, "merchant-token", "We are a different company.", KEY);
    expect(res.appeal.statements_submitted).toBe(1);
    const req = calls[0]!;
    expect(new URL(req.url).pathname).toBe(`/v1/cases/${REVIEW_CASE_ID}/appeal`);
    expect(req.headers.get("Authorization")).toBe("Bearer merchant-token");
    expect(req.headers.get("Idempotency-Key")).toBe(KEY);
    expect(await req.json()).toEqual({ statement: "We are a different company." });
  });

  it("rejects with claim_required for an unclaimed session", async () => {
    const { impl } = recordingFetch(() =>
      jsonResponse(403, { type: "about:blank", title: "Claim required", status: 403, code: "claim_required" }),
    );
    const api = createApiClient(BASE, impl);
    await expect(api.submitAppeal(REVIEW_CASE_ID, "t", "text", KEY)).rejects.toMatchObject({ code: "claim_required" });
  });
});

describe("toApiError", () => {
  it("falls back to unknown for non-problem bodies and caps field errors", () => {
    expect(toApiError(502, "<html>")).toMatchObject({ status: 502, code: "unknown" });
    const many = Array.from({ length: 80 }, (_, i) => ({ pointer: `/x/${i}`, detail: "d" }));
    expect(toApiError(422, { code: "validation_failed", errors: many }).errors).toHaveLength(50);
  });
});
