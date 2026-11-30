/**
 * Staff (analyst) session for the reviewer console (ADR-0010).
 *
 * The access token is kept in `sessionStorage` (per tab, cleared when the tab closes), never in localStorage, cookies
 * readable by other origins, the URL, logs or analytics. Claims are decoded **for display only** (who is signed in,
 * which controls to offer); the API verifies the token and enforces every role and tenant rule.
 */

export type StaffRole = "analyst" | "senior_analyst";

export interface StaffSession {
  readonly token: string;
  readonly subject: string;
  readonly roles: readonly string[];
  /** Epoch milliseconds. */
  readonly expiresAt: number;
}

const STORAGE_KEY = "onboardkit.staff";
const ROLES_CLAIM_URI = "https://onboardkit.example/roles";
/** Same shape the API accepts for an analyst subject (no `@`, so never an email). */
const SUBJECT_PATTERN = /^[A-Za-z0-9|._:-]{1,255}$/;

function base64UrlDecode(segment: string): string | null {
  try {
    const padded = segment.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(segment.length / 4) * 4, "=");
    const binary = atob(padded);
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  } catch {
    return null;
  }
}

/** Decode (not verify) a staff JWT's display claims. Returns null for anything malformed or expired. */
export function decodeStaffToken(token: string, now: number = Date.now()): StaffSession | null {
  const parts = token.split(".");
  if (parts.length !== 3 || !parts[1]) return null;
  const json = base64UrlDecode(parts[1]);
  if (!json) return null;
  let claims: unknown;
  try {
    claims = JSON.parse(json);
  } catch {
    return null;
  }
  if (claims === null || typeof claims !== "object") return null;
  const { sub, exp } = claims as { sub?: unknown; exp?: unknown };
  const rawRoles = (claims as Record<string, unknown>).roles ?? (claims as Record<string, unknown>)[ROLES_CLAIM_URI];
  if (typeof sub !== "string" || !SUBJECT_PATTERN.test(sub)) return null;
  if (typeof exp !== "number" || exp * 1000 <= now) return null;
  const roles = (typeof rawRoles === "string" ? rawRoles.split(/\s+/) : Array.isArray(rawRoles) ? rawRoles : []).filter(
    (r): r is string => typeof r === "string" && r.length > 0,
  );
  return { token, subject: sub, roles, expiresAt: exp * 1000 };
}

/** `senior_analyst` includes every `analyst` permission (openapi `staffBearer`). */
export function hasRole(session: StaffSession | null, role: StaffRole): boolean {
  if (!session) return false;
  if (role === "analyst") return session.roles.includes("analyst") || session.roles.includes("senior_analyst");
  return session.roles.includes(role);
}

export function isReviewer(session: StaffSession | null): boolean {
  return hasRole(session, "analyst");
}

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

export function saveStaffToken(token: string): StaffSession | null {
  const session = decodeStaffToken(token);
  if (!session) return null;
  try {
    storage()?.setItem(STORAGE_KEY, token);
  } catch {
    // Storage blocked: the session lasts for this page view only.
  }
  return session;
}

export function loadStaffSession(now: number = Date.now()): StaffSession | null {
  let token: string | null = null;
  try {
    token = storage()?.getItem(STORAGE_KEY) ?? null;
  } catch {
    return null;
  }
  if (!token) return null;
  const session = decodeStaffToken(token, now);
  if (!session) clearStaffSession();
  return session;
}

export function clearStaffSession(): void {
  try {
    storage()?.removeItem(STORAGE_KEY);
  } catch {
    // ignore
  }
}
