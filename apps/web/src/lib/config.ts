/**
 * Runtime configuration, read on the server per request.
 *
 * `NEXT_PUBLIC_API_URL` is read with a computed key so Next.js does not inline the build-time value: the same image
 * can then point at different API origins (compose, Fly sandbox) without a rebuild. The value reaches the client as
 * a prop and is also used for the CSP `connect-src`.
 */
const API_URL_VAR = "NEXT_PUBLIC_API_URL";
const DEFAULT_API_URL = "http://localhost:8000";

export function getApiBaseUrl(env: Record<string, string | undefined> = process.env): string {
  const raw = env[API_URL_VAR]?.trim();
  if (!raw) return DEFAULT_API_URL;
  try {
    const url = new URL(raw);
    if (url.protocol !== "http:" && url.protocol !== "https:") return DEFAULT_API_URL;
    return url.toString().replace(/\/+$/, "");
  } catch {
    return DEFAULT_API_URL;
  }
}

export function getApiOrigin(env: Record<string, string | undefined> = process.env): string {
  return new URL(getApiBaseUrl(env)).origin;
}
