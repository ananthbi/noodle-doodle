/**
 * In-test stub of the OnboardKit API for web-only journey tests. Shapes come from the generated OpenAPI types.
 * The SSE endpoint returns the events after `Last-Event-ID` and then closes, sending `retry:` so the client
 * reconnects quickly; tests push new events to simulate the worker.
 */
import type { Page, Route } from "@playwright/test";
import type { CaseStreamEvent, CaseView, Session } from "../src/api/types";

export const API = "http://api.test.invalid";
export const CASE_ID = "case_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b";
const MERCHANT_ID = "mrc_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c";
const TOKEN = "test-session-token-not-a-real-jwt-0000";

type EventInput = { [K in CaseStreamEvent["type"]]: { type: K; data: Extract<CaseStreamEvent, { type: K }>["data"] } }[CaseStreamEvent["type"]];

export interface MockApi {
  readonly view: CaseView;
  readonly requests: { method: string; path: string; headers: Record<string, string>; body: unknown }[];
  push(...events: EventInput[]): void;
  update(patch: Partial<CaseView>): void;
  onConfirm?: () => void;
  onMessage?: () => void;
}

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key, Last-Event-ID, Cache-Control, Accept",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
};

export async function installMockApi(page: Page): Promise<MockApi> {
  const events: CaseStreamEvent[] = [];
  let seq = 0;
  const view: CaseView = {
    id: CASE_ID,
    status: "intake",
    created_at: "2026-11-27T10:00:00Z",
    updated_at: "2026-11-27T10:00:00Z",
    claimed: false,
    profile: null,
    profile_revision: 0,
    required_checks: [],
    checks: [],
    last_event_cursor: "0",
  };

  const api: MockApi = {
    view,
    requests: [],
    push(...inputs) {
      for (const input of inputs) {
        seq += 1;
        events.push({
          id: String(seq),
          type: input.type,
          case_id: CASE_ID,
          occurred_at: new Date().toISOString(),
          data: input.data,
        } as CaseStreamEvent);
      }
      view.last_event_cursor = String(seq);
    },
    update(patch) {
      Object.assign(view, patch);
    },
  };
  api.push({ type: "case.created", data: {} });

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
    api.requests.push({ method, path: url.pathname, headers, body: request.postDataJSON() as unknown });

    const caseBase = `/v1/cases/${CASE_ID}`;
    if (method !== "GET" && !headers["idempotency-key"]) {
      await json(route, 400, { type: "about:blank", title: "missing", status: 400, code: "idempotency_key_missing" });
      return;
    }
    if (url.pathname !== "/v1/sessions" && headers["authorization"] !== `Bearer ${TOKEN}`) {
      await json(route, 401, { type: "about:blank", title: "unauthenticated", status: 401, code: "unauthenticated" });
      return;
    }

    if (method === "POST" && url.pathname === "/v1/sessions") {
      const session: Session = {
        case_id: CASE_ID,
        merchant_id: MERCHANT_ID,
        session_token: TOKEN,
        token_type: "Bearer",
        expires_at: new Date(Date.now() + 86_400_000).toISOString(),
        event_cursor: "1",
      };
      await json(route, 201, session);
      return;
    }
    if (method === "POST" && url.pathname === `${caseBase}/messages`) {
      await json(route, 202, { message_id: "msg_0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5d", event_cursor: String(seq) });
      api.onMessage?.();
      return;
    }
    if (method === "POST" && url.pathname === `${caseBase}/confirm`) {
      await json(route, 202, { profile_revision: view.profile_revision, event_cursor: String(seq) });
      api.onConfirm?.();
      return;
    }
    if (method === "POST" && url.pathname === `${caseBase}/claim`) {
      view.claimed = true;
      if (view.appeal) view.appeal = { ...view.appeal, can_submit: view.appeal.status === "open" };
      await json(route, 202, { claim_status: "claimed" });
      return;
    }
    if (method === "POST" && url.pathname === `${caseBase}/appeal`) {
      // Mirrors submitAppeal: claimed session, open appeal, statement cap.
      const appeal = view.appeal;
      if (!view.claimed) {
        await json(route, 403, { type: "about:blank", title: "claim required", status: 403, code: "claim_required" });
        return;
      }
      if (!appeal) {
        await json(route, 409, { type: "about:blank", title: "no appeal", status: 409, code: "appeal_not_available" });
        return;
      }
      if (appeal.status !== "open") {
        await json(route, 409, { type: "about:blank", title: "closed", status: 409, code: "appeal_closed" });
        return;
      }
      if (appeal.statements_submitted >= appeal.max_statements) {
        await json(route, 409, { type: "about:blank", title: "limit", status: 409, code: "appeal_statement_limit_reached" });
        return;
      }
      const submitted = appeal.statements_submitted + 1;
      view.appeal = {
        ...appeal,
        statements_submitted: submitted,
        can_submit: submitted < appeal.max_statements,
        template_id: "appeal.received",
        message: "We received your details. A person will review them.",
      };
      api.push({
        type: "appeal.statement_received",
        data: { appeal_id: appeal.id, statements_submitted: submitted, template_id: "appeal.received", message: view.appeal.message },
      });
      await json(route, 202, { appeal: view.appeal, event_cursor: String(seq) });
      return;
    }
    if (method === "GET" && url.pathname === caseBase) {
      await json(route, 200, view);
      return;
    }
    if (method === "GET" && url.pathname === `${caseBase}/events`) {
      const after = headers["last-event-id"] ?? url.searchParams.get("cursor");
      const start = after ? Number(after) : 0;
      const body =
        "retry: 100\n\n" +
        events
          .filter((event) => Number(event.id) > start)
          .map((event) => `id: ${event.id}\nevent: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`)
          .join("");
      await route.fulfill({
        status: 200,
        headers: { ...CORS, "Content-Type": "text/event-stream", "Cache-Control": "no-store" },
        body,
      });
      return;
    }
    await json(route, 404, { type: "about:blank", title: "not found", status: 404, code: "not_found" });
  });

  return api;
}
