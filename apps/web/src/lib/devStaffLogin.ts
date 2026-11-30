/**
 * DEV-ONLY STAFF SIGN-IN (ENV=local|test). NOT A PRODUCTION AUTH FLOW.
 *
 * Production analysts sign in through the tenant's OIDC IdP (ADR-0010, MFA at the IdP). That browser redirect flow
 * does not exist yet, so for local stacks and E2E the console can mint a token from the API's dev issuer
 * (`POST /dev-oidc/token`, mounted by the API only when its own ENV is local|test; see
 * services/api/src/onboardkit_api/routes/health.py). The endpoint is deliberately not in the public OpenAPI
 * contract, so the tiny response check here is the only hand-written shape in the web app, and it is dev-only.
 *
 * Two independent gates keep it out of production:
 *  1. The web server renders the dev sign-in only when its runtime `ENV` is `local` or `test` (read per request on
 *     the server, never inlined at build time). Any other value, or no value, renders the SSO notice instead.
 *  2. The API does not mount `/dev-oidc/*` outside local|test, so even a forced request gets 404.
 */
import { ApiError, newIdempotencyKey, toApiError } from "@/api/client";

const ENV_VAR = "ENV";
const DEV_ENVS: ReadonlySet<string> = new Set(["local", "test"]);

export function isDevStaffLoginEnabled(env: Record<string, string | undefined> = process.env): boolean {
  const value = env[ENV_VAR]?.trim().toLowerCase();
  return value !== undefined && DEV_ENVS.has(value);
}

export const DEV_ROLE_OPTIONS = ["analyst", "senior_analyst"] as const;
export type DevRole = (typeof DEV_ROLE_OPTIONS)[number];

/** Analyst subject ids are pseudonymous IdP subjects: no `@`, so an email can never be typed in here. */
export const DEV_SUBJECT_PATTERN = /^[A-Za-z0-9|._:-]{1,200}$/;

/**
 * Tenant the dev token is scoped to. Staff tenancy normally comes from the IdP organization (`org_id`, mapped
 * server-side by the API's STAFF_ORG_TENANTS); the dev issuer's `tenant_id` (a `tid` claim) stands in for it and the
 * API trusts that claim only when its ENV is local|test. Must match the API's `DevTokenRequest.tenant_id` pattern.
 */
export const DEV_STAFF_TENANT_ID = "ten_default";

export async function fetchDevStaffToken(
  apiBaseUrl: string,
  subject: string,
  role: DevRole,
  fetchImpl: typeof fetch = fetch,
  tenantId: string = DEV_STAFF_TENANT_ID,
): Promise<string> {
  let response: Response;
  try {
    response = await fetchImpl(`${apiBaseUrl}/dev-oidc/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": newIdempotencyKey() },
      body: JSON.stringify({ sub: subject, roles: [role], tenant_id: tenantId }),
      credentials: "omit",
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "network_error");
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) throw toApiError(response.status, body);
  const token = body !== null && typeof body === "object" ? (body as { access_token?: unknown }).access_token : null;
  if (typeof token !== "string" || token.length < 20 || token.length > 8192) {
    throw new ApiError(response.status, "unknown");
  }
  return token;
}
