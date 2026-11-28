// k6 load smoke (QA Q-1, M1 exit criterion): 100 virtual merchant sessions against the compose stack.
//
//   make load            # k6 run --summary-export tests/load/results/smoke-summary.json tests/load/smoke.js
//   API_URL=http://localhost:8000 k6 run tests/load/smoke.js
//
// Each VU runs exactly one session: POST /v1/sessions -> POST /v1/cases/{id}/messages -> GET /v1/cases/{id}
// (twice, the way the web re-reads after a stream hint). Those are the synchronous endpoints, tagged kind=sync,
// and the SLO is enforced here: p95 < 500 ms. SSE is long-lived and asynchronous, so it is not part of the gate.
//
// Session starts are staggered (START_SPREAD_S, default 20 s) with a 1 s think time between calls, so all 100
// sessions are live inside a ~25 s window, like real merchants. A zero-spread thundering herd (100 POSTs in the
// same millisecond) is a different test: measured locally on one api process it gave p95 ~1.1 s for sessions and
// messages (DB pool 10 + DBOS enqueue), versus p95 ~22 ms staggered. Set START_SPREAD_S=0 to reproduce it.
//
// 100 session creations from one runner IP stay under the api's anonymous rate limit (600/min per client IP,
// RATE_LIMIT_PER_MINUTE); every later call is counted per session principal. Synthetic text only.
import { check, fail, sleep } from "k6";
import crypto from "k6/crypto";
import encoding from "k6/encoding";
import http from "k6/http";

const API_URL = (__ENV.API_URL || "http://localhost:8000").replace(/\/+$/, "");
const SESSIONS = Number(__ENV.SESSIONS || 100);
const START_SPREAD_S = Number(__ENV.START_SPREAD_S ?? 20);
const THINK_S = Number(__ENV.THINK_S ?? 1);

export const options = {
  scenarios: {
    sessions: {
      executor: "per-vu-iterations",
      vus: SESSIONS,
      iterations: 1,
      maxDuration: "5m",
    },
  },
  thresholds: {
    "http_req_duration{kind:sync}": ["p(95)<500"],
    "http_req_failed{kind:sync}": ["rate<0.01"],
    checks: ["rate>0.99"],
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
};

function idempotencyKey() {
  // 32 base64url chars from 24 random bytes; the contract wants 16..255 characters.
  return encoding.b64encode(crypto.randomBytes(24), "rawurl");
}

function postJson(url, body, token, name) {
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json",
    "Idempotency-Key": idempotencyKey(),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  return http.post(url, JSON.stringify(body), { headers, tags: { kind: "sync", name } });
}

export default function () {
  // Stagger session starts across START_SPREAD_S; the delay is not part of any request timing.
  sleep(((__VU - 1) / SESSIONS) * START_SPREAD_S);
  const session = postJson(`${API_URL}/v1/sessions`, { locale: "en-US" }, null, "POST /v1/sessions");
  if (!check(session, { "session 201": (r) => r.status === 201 })) {
    fail(`POST /v1/sessions returned ${session.status}`);
  }
  const { case_id: caseId, session_token: token } = session.json();

  const message = postJson(
    `${API_URL}/v1/cases/${caseId}/messages`,
    { text: "Load test merchant: I sell handmade synthetic widgets online. It's just me." },
    token,
    "POST /v1/cases/{id}/messages",
  );
  check(message, {
    "message 202": (r) => r.status === 202,
    "message has event_cursor": (r) => r.status === 202 && typeof r.json("event_cursor") === "string",
  });

  for (let i = 0; i < 2; i += 1) {
    sleep(THINK_S);
    const view = http.get(`${API_URL}/v1/cases/${caseId}`, {
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      tags: { kind: "sync", name: "GET /v1/cases/{id}" },
    });
    check(view, {
      "case 200": (r) => r.status === 200,
      "case id matches": (r) => r.status === 200 && r.json("id") === caseId,
    });
  }
}
