/**
 * In-test stub of the reviewer API (`/v1/review/**`) and the local/test dev issuer (`/dev-oidc/token`) for web-only
 * reviewer-console journeys. Shapes come from the generated OpenAPI types via the shared synthetic fixtures. The
 * stub enforces the rules the UI must surface: Idempotency-Key on POSTs, assignee-only decisions, pinned-policy
 * bounds (422 decision_outside_policy) and the four-eyes refusal for the original decider (409 four_eyes_conflict).
 */
import type { Page, Route } from "@playwright/test";
import type {
  ApproveReviewDecision,
  AppealDecisionRequest,
  ReviewCaseEvidence,
  ReviewDecisionRequest,
} from "../src/api/types";
import { fakeStaffJwt, j3Pack, j9AppealPack } from "../src/testing/reviewFixtures";
import { API } from "./mockApi";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key, Last-Event-ID, Cache-Control, Accept",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
};

export interface ReviewMockApi {
  readonly packs: Map<string, ReviewCaseEvidence>;
  readonly requests: { method: string; path: string; headers: Record<string, string>; body: unknown }[];
  /** Reason codes the "server" treats as outside the pinned policy (simulates a stale page). */
  outsidePolicyReasons: Set<string>;
  /** Subjects that made the decision under appeal (refused with four_eyes_conflict). */
  originalDeciders: Set<string>;
}

function claimsOf(authorization: string | undefined): { sub: string; roles: string[] } | null {
  const token = authorization?.replace(/^Bearer /, "");
  const payload = token?.split(".")[1];
  if (!payload) return null;
  try {
    const json = Buffer.from(payload.replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("utf8");
    const claims = JSON.parse(json) as { sub?: string; roles?: string[] };
    return claims.sub ? { sub: claims.sub, roles: claims.roles ?? [] } : null;
  } catch {
    return null;
  }
}

const problem = (status: number, code: string, extra: Record<string, unknown> = {}) => ({
  type: `https://onboardkit.example/problems/${code}`,
  title: code,
  status,
  code,
  ...extra,
});

export async function installReviewMockApi(page: Page): Promise<ReviewMockApi> {
  const j3 = j3Pack();
  const j9 = j9AppealPack();
  const api: ReviewMockApi = {
    packs: new Map([
      [j3.case.id, j3],
      [j9.case.id, j9],
    ]),
    requests: [],
    outsidePolicyReasons: new Set(["documents_satisfactory"]),
    originalDeciders: new Set(),
  };

  const json = (route: Route, status: number, body: unknown) =>
    route.fulfill({ status, headers: { ...CORS, "Content-Type": "application/json" }, body: JSON.stringify(body) });

  await page.route(`${API}/**`, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    if (method === "OPTIONS") {
      await route.fulfill({ status: 204, headers: CORS });
      return;
    }
    const headers = await request.allHeaders();
    const body = request.postDataJSON() as unknown;
    api.requests.push({ method, path: url.pathname, headers, body });

    if (method === "POST" && !headers["idempotency-key"]) {
      await json(route, 400, problem(400, "idempotency_key_missing"));
      return;
    }

    if (method === "POST" && url.pathname === "/dev-oidc/token") {
      const { sub, roles } = body as { sub: string; roles: string[] };
      const exp = Math.floor(Date.now() / 1000) + 900;
      await json(route, 200, { access_token: fakeStaffJwt({ sub, roles, exp, iss: "dev", aud: "onboardkit-api" }), token_type: "Bearer" });
      return;
    }

    const who = claimsOf(headers["authorization"]);
    if (!who) {
      await json(route, 401, problem(401, "unauthenticated"));
      return;
    }
    const senior = who.roles.includes("senior_analyst");
    if (!senior && !who.roles.includes("analyst")) {
      await json(route, 403, problem(403, "forbidden"));
      return;
    }

    const view = (pack: ReviewCaseEvidence): ReviewCaseEvidence => ({
      ...pack,
      review_item: { ...pack.review_item, assigned_to_me: pack.review_item.assignee === who.sub },
    });

    if (method === "GET" && url.pathname === "/v1/review/cases") {
      const kind = url.searchParams.get("kind");
      const items = [...api.packs.values()]
        .filter((p) => (p.review_item.kind === "appeal" ? p.appeal?.status === "open" : p.case.status === "in_review"))
        .map((p) => view(p).review_item)
        .filter((item) => !kind || item.kind === kind);
      await json(route, 200, { items, next_cursor: null });
      return;
    }

    const match = /^\/v1\/review\/cases\/([^/]+)(\/.*)?$/.exec(url.pathname);
    const pack = match ? api.packs.get(match[1]!) : undefined;
    if (!match || !pack) {
      await json(route, 404, problem(404, "not_found"));
      return;
    }
    const action = match[2] ?? "";
    const item = pack.review_item;

    if (method === "GET" && action === "") {
      await json(route, 200, view(pack));
      return;
    }

    if (method === "POST" && (action === "/assign" || action === "/unassign")) {
      const req = body as { review_item_id: string; expected_assignee?: string | null };
      if (req.review_item_id !== item.review_item_id) {
        await json(route, 409, problem(409, "review_item_not_open"));
        return;
      }
      if ((req.expected_assignee ?? null) !== (item.assignee ?? null)) {
        await json(route, 409, problem(409, "review_assignment_conflict"));
        return;
      }
      const assignee = action === "/assign" ? who.sub : null;
      api.packs.set(pack.case.id, {
        ...pack,
        review_item: { ...item, assignee, assigned_at: assignee ? new Date().toISOString() : null },
      });
      await json(route, 200, { review_item_id: item.review_item_id, assignee, assigned_to_me: assignee === who.sub });
      return;
    }

    if (method === "POST" && action === "/decision") {
      const req = body as ReviewDecisionRequest;
      if (item.assignee !== who.sub) {
        await json(route, 409, problem(409, "review_assignment_conflict"));
        return;
      }
      if (api.outsidePolicyReasons.has(req.reason_code)) {
        await json(
          route,
          422,
          problem(422, "decision_outside_policy", { errors: [{ pointer: "/reason_code", detail: "not in the pinned review.reason_codes.approve" }] }),
        );
        return;
      }
      const limit = (req as ApproveReviewDecision).monthly_limit;
      if (limit && limit.amount_minor > (pack.approval_options?.max_monthly_limit.amount_minor ?? 0)) {
        await json(route, 422, problem(422, "decision_outside_policy", { errors: [{ pointer: "/monthly_limit", detail: "exceeds pinned T2 limit" }] }));
        return;
      }
      const status = req.outcome === "approve" ? "awaiting_payment" : "declined";
      api.packs.set(pack.case.id, { ...pack, case: { ...pack.case, status } });
      await json(route, 200, {
        status: "decided",
        review_item_id: item.review_item_id,
        decision_id: "dec_0193b000-0000-7000-8000-000000000099",
        proposal_id: null,
        case_status: status,
        tier: req.outcome === "approve" ? "T2_CONDITIONAL" : "DECLINE",
        decided_at: new Date().toISOString(),
      });
      return;
    }

    if (method === "POST" && action === "/appeal/decision") {
      const req = body as AppealDecisionRequest;
      if (!senior) {
        await json(route, 403, problem(403, "forbidden"));
        return;
      }
      if (api.originalDeciders.has(who.sub)) {
        await json(route, 409, problem(409, "four_eyes_conflict"));
        return;
      }
      if (item.assignee !== who.sub) {
        await json(route, 409, problem(409, "review_assignment_conflict"));
        return;
      }
      const outcome = req.outcome === "overturn" ? "overturned" : "upheld";
      api.packs.set(pack.case.id, {
        ...pack,
        case: { ...pack.case, status: outcome === "overturned" ? "awaiting_payment" : "declined" },
        appeal: pack.appeal ? { ...pack.appeal, status: "decided", outcome, decided_at: new Date().toISOString() } : null,
      });
      await json(route, 200, {
        appeal_id: req.appeal_id,
        outcome,
        decision_id: "dec_0193b000-0000-7000-8000-000000000098",
        case_status: outcome === "overturned" ? "awaiting_payment" : "declined",
        decided_at: new Date().toISOString(),
      });
      return;
    }

    await json(route, 404, problem(404, "not_found"));
  });

  return api;
}
