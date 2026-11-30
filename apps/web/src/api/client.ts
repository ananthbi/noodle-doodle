/**
 * Typed API client built on the generated OpenAPI `paths` (openapi-fetch). No hand-written request or
 * response types: everything is inferred from `schema.d.ts`.
 *
 * Privacy: request bodies are never logged. Errors carry only the RFC 9457 `code`, `status` and `trace_id`.
 */
import createClient from "openapi-fetch";
import type { paths } from "./schema";
import type {
  AppealAccepted,
  AppealDecisionRequest,
  AppealDecisionResult,
  CaseView,
  ClaimStatus,
  ConfirmReviewDecisionRequest,
  FieldError,
  ProblemCode,
  ProfileEdits,
  ReviewAssignment,
  ReviewCaseEvidence,
  ReviewDecisionRequest,
  ReviewDecisionResult,
  ReviewQueuePage,
  ReviewQueueQuery,
  Session,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: ProblemCode | "network_error" | "unknown";
  readonly traceId: string | undefined;
  /** Field-level problems (`validation_failed`, `decision_outside_policy`). Server text, render as plain text. */
  readonly errors: readonly FieldError[];

  constructor(status: number, code: ApiError["code"], traceId?: string, errors: readonly FieldError[] = []) {
    super(`API error ${status} (${code})`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.traceId = traceId;
    this.errors = errors;
  }
}

export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/**
 * Create a session, retrying the same Idempotency-Key after transient failures. The API releases the
 * bearer token at most once per key: if a token was already released for this key (our earlier response
 * was lost), it answers 409 `session_already_issued` and we start over once with a fresh key.
 */
export async function createSessionOnce(
  api: Pick<ApiClient, "createSession">,
  idempotencyKey: string,
  locale: string,
  makeKey: () => string = newIdempotencyKey,
): Promise<Session> {
  try {
    return await api.createSession(idempotencyKey, locale);
  } catch (err) {
    if (err instanceof ApiError && err.code === "session_already_issued") {
      return api.createSession(makeKey(), locale);
    }
    throw err;
  }
}

function toFieldErrors(value: unknown): FieldError[] {
  if (!Array.isArray(value)) return [];
  const out: FieldError[] = [];
  for (const item of value.slice(0, 50)) {
    if (item !== null && typeof item === "object") {
      const { pointer, detail } = item as { pointer?: unknown; detail?: unknown };
      if (typeof pointer === "string" && typeof detail === "string") {
        out.push({ pointer: pointer.slice(0, 200), detail: detail.slice(0, 300) });
      }
    }
  }
  return out;
}

export function toApiError(status: number, body: unknown): ApiError {
  if (body !== null && typeof body === "object" && "code" in body) {
    const problem = body as { code?: unknown; trace_id?: unknown; errors?: unknown };
    const code = typeof problem.code === "string" ? (problem.code as ProblemCode) : "unknown";
    const traceId = typeof problem.trace_id === "string" ? problem.trace_id : undefined;
    return new ApiError(status, code, traceId, toFieldErrors(problem.errors));
  }
  return new ApiError(status, "unknown");
}

type Result<T> = { data?: T; error?: unknown; response: Response };

async function call<T>(run: () => Promise<Result<T>>): Promise<T> {
  let result: Result<T>;
  try {
    result = await run();
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "network_error");
  }
  if (result.data !== undefined && result.response.ok) {
    return result.data;
  }
  throw toApiError(result.response.status, result.error);
}

const bearer = (token: string): { Authorization: string } => ({
  Authorization: `Bearer ${token}`,
});

export interface ApiClient {
  createSession(idempotencyKey: string, locale?: string): Promise<Session>;
  getCase(caseId: string, token: string, signal?: AbortSignal): Promise<CaseView>;
  postMessage(
    caseId: string,
    token: string,
    text: string,
    idempotencyKey: string,
  ): Promise<{ message_id: string; event_cursor: string }>;
  confirmProfile(
    caseId: string,
    token: string,
    profileRevision: number,
    edits: ProfileEdits | undefined,
    idempotencyKey: string,
  ): Promise<{ profile_revision: number; event_cursor: string }>;
  claimCase(
    caseId: string,
    token: string,
    email: string,
    idempotencyKey: string,
  ): Promise<ClaimStatus>;
  /** Merchant statement for an open appeal (needs a claimed session, else 403 `claim_required`). */
  submitAppeal(caseId: string, token: string, statement: string, idempotencyKey: string): Promise<AppealAccepted>;
}

export function createApiClient(baseUrl: string, fetchImpl?: typeof fetch): ApiClient {
  const client = createClient<paths>({
    baseUrl,
    ...(fetchImpl ? { fetch: fetchImpl } : {}),
  });

  return {
    createSession(idempotencyKey, locale) {
      return call(() =>
        client.POST("/v1/sessions", {
          params: { header: { "Idempotency-Key": idempotencyKey } },
          body: { locale: locale ?? "en-US" },
        }),
      );
    },
    getCase(caseId, token, signal) {
      return call(() =>
        client.GET("/v1/cases/{case_id}", {
          params: { path: { case_id: caseId } },
          headers: bearer(token),
          ...(signal ? { signal } : {}),
        }),
      );
    },
    postMessage(caseId, token, text, idempotencyKey) {
      return call(() =>
        client.POST("/v1/cases/{case_id}/messages", {
          params: {
            path: { case_id: caseId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          headers: bearer(token),
          body: { text },
        }),
      );
    },
    confirmProfile(caseId, token, profileRevision, edits, idempotencyKey) {
      return call(() =>
        client.POST("/v1/cases/{case_id}/confirm", {
          params: {
            path: { case_id: caseId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          headers: bearer(token),
          body: edits
            ? { profile_revision: profileRevision, edits }
            : { profile_revision: profileRevision },
        }),
      );
    },
    async claimCase(caseId, token, email, idempotencyKey) {
      const res = await call(() =>
        client.POST("/v1/cases/{case_id}/claim", {
          params: {
            path: { case_id: caseId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          headers: bearer(token),
          body: { email },
        }),
      );
      return res.claim_status;
    },
    submitAppeal(caseId, token, statement, idempotencyKey) {
      return call(() =>
        client.POST("/v1/cases/{case_id}/appeal", {
          params: {
            path: { case_id: caseId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          headers: bearer(token),
          body: { statement },
        }),
      );
    },
  };
}

/**
 * Reviewer console client (`staffBearer`, ADR-0010). The token is read per call so a re-sign-in takes effect
 * without rebuilding the client. Analyst notes and decisions are request bodies only: never logged or cached.
 */
export interface ReviewClient {
  listReviewQueue(query: ReviewQueueQuery, signal?: AbortSignal): Promise<ReviewQueuePage>;
  getReviewCase(caseId: string, signal?: AbortSignal): Promise<ReviewCaseEvidence>;
  assign(
    caseId: string,
    body: { review_item_id: string; assignee: string; expected_assignee: string | null },
    idempotencyKey: string,
  ): Promise<ReviewAssignment>;
  unassign(
    caseId: string,
    body: { review_item_id: string; expected_assignee: string | null },
    idempotencyKey: string,
  ): Promise<ReviewAssignment>;
  decide(caseId: string, body: ReviewDecisionRequest, idempotencyKey: string): Promise<ReviewDecisionResult>;
  confirmDecision(
    caseId: string,
    body: ConfirmReviewDecisionRequest,
    idempotencyKey: string,
  ): Promise<ReviewDecisionResult>;
  decideAppeal(caseId: string, body: AppealDecisionRequest, idempotencyKey: string): Promise<AppealDecisionResult>;
}

export function createReviewClient(
  baseUrl: string,
  getToken: () => string | null,
  fetchImpl?: typeof fetch,
): ReviewClient {
  const client = createClient<paths>({
    baseUrl,
    ...(fetchImpl ? { fetch: fetchImpl } : {}),
  });

  const auth = (): { Authorization: string } => {
    const token = getToken();
    if (!token) throw new ApiError(401, "unauthenticated");
    return bearer(token);
  };

  const post = (caseId: string, idempotencyKey: string) => ({
    params: {
      path: { case_id: caseId },
      header: { "Idempotency-Key": idempotencyKey },
    },
    headers: auth(),
  });

  return {
    async listReviewQueue(query, signal) {
      const headers = auth();
      return call(() =>
        client.GET("/v1/review/cases", {
          params: { query },
          headers,
          ...(signal ? { signal } : {}),
        }),
      );
    },
    async getReviewCase(caseId, signal) {
      const headers = auth();
      return call(() =>
        client.GET("/v1/review/cases/{case_id}", {
          params: { path: { case_id: caseId } },
          headers,
          ...(signal ? { signal } : {}),
        }),
      );
    },
    async assign(caseId, body, idempotencyKey) {
      const init = post(caseId, idempotencyKey);
      return call(() => client.POST("/v1/review/cases/{case_id}/assign", { ...init, body }));
    },
    async unassign(caseId, body, idempotencyKey) {
      const init = post(caseId, idempotencyKey);
      return call(() => client.POST("/v1/review/cases/{case_id}/unassign", { ...init, body }));
    },
    async decide(caseId, body, idempotencyKey) {
      const init = post(caseId, idempotencyKey);
      return call(() => client.POST("/v1/review/cases/{case_id}/decision", { ...init, body }));
    },
    async confirmDecision(caseId, body, idempotencyKey) {
      const init = post(caseId, idempotencyKey);
      return call(() => client.POST("/v1/review/cases/{case_id}/decision/confirm", { ...init, body }));
    },
    async decideAppeal(caseId, body, idempotencyKey) {
      const init = post(caseId, idempotencyKey);
      return call(() => client.POST("/v1/review/cases/{case_id}/appeal/decision", { ...init, body }));
    },
  };
}
