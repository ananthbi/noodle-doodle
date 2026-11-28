/**
 * Typed API client built on the generated OpenAPI `paths` (openapi-fetch). No hand-written request or
 * response types: everything is inferred from `schema.d.ts`.
 *
 * Privacy: request bodies are never logged. Errors carry only the RFC 9457 `code`, `status` and `trace_id`.
 */
import createClient from "openapi-fetch";
import type { paths } from "./schema";
import type {
  CaseView,
  ClaimStatus,
  ProblemCode,
  ProfileEdits,
  Session,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: ProblemCode | "network_error" | "unknown";
  readonly traceId: string | undefined;

  constructor(status: number, code: ApiError["code"], traceId?: string) {
    super(`API error ${status} (${code})`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.traceId = traceId;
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

function toApiError(status: number, body: unknown): ApiError {
  if (body !== null && typeof body === "object" && "code" in body) {
    const problem = body as { code?: unknown; trace_id?: unknown };
    const code = typeof problem.code === "string" ? (problem.code as ProblemCode) : "unknown";
    const traceId = typeof problem.trace_id === "string" ? problem.trace_id : undefined;
    return new ApiError(status, code, traceId);
  }
  return new ApiError(status, "unknown");
}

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
}

export function createApiClient(baseUrl: string, fetchImpl?: typeof fetch): ApiClient {
  const client = createClient<paths>({
    baseUrl,
    ...(fetchImpl ? { fetch: fetchImpl } : {}),
  });

  const bearer = (token: string): { Authorization: string } => ({
    Authorization: `Bearer ${token}`,
  });

  async function call<T>(
    run: () => Promise<{ data?: T; error?: unknown; response: Response }>,
  ): Promise<T> {
    let result: { data?: T; error?: unknown; response: Response };
    try {
      result = await run();
    } catch {
      throw new ApiError(0, "network_error");
    }
    if (result.data !== undefined && result.response.ok) {
      return result.data;
    }
    throw toApiError(result.response.status, result.error);
  }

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
  };
}
