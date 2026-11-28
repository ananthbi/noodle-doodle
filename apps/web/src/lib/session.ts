/**
 * Session token storage.
 *
 * The contract says not to persist the session JWT in localStorage. To meet FR-1.6 (state survives refresh) we keep
 * it in `sessionStorage`, which is per-tab and cleared when the tab closes. Cross-device resume needs the email
 * magic-link flow (no verify endpoint yet; see docs/plan/coordination.md). The token is never logged and never
 * put in the URL.
 */

export interface StoredSession {
  readonly token: string;
  readonly expiresAt: string;
}

const KEY_PREFIX = "onboardkit.session.";

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null; // Storage can throw when blocked by browser settings.
  }
}

export function saveSession(caseId: string, session: StoredSession): void {
  try {
    storage()?.setItem(KEY_PREFIX + caseId, JSON.stringify(session));
  } catch {
    // Quota or privacy mode: the app still works for this page view.
  }
}

export function loadSession(caseId: string, now: Date = new Date()): StoredSession | null {
  const raw = storage()?.getItem(KEY_PREFIX + caseId);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<StoredSession>;
    if (typeof parsed.token !== "string" || typeof parsed.expiresAt !== "string") return null;
    if (Date.parse(parsed.expiresAt) <= now.getTime()) {
      clearSession(caseId);
      return null;
    }
    return { token: parsed.token, expiresAt: parsed.expiresAt };
  } catch {
    return null;
  }
}

export function clearSession(caseId: string): void {
  try {
    storage()?.removeItem(KEY_PREFIX + caseId);
  } catch {
    // ignore
  }
}

const CASE_ID_PATTERN =
  /^case_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export function isCaseId(value: string): boolean {
  return CASE_ID_PATTERN.test(value);
}
