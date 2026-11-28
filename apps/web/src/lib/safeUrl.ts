/**
 * URLs from the API (vendor action links, payment approve links) are untrusted input. Only absolute http(s)
 * URLs are rendered as links; anything else (javascript:, data:, relative paths) is dropped.
 */
export function safeExternalUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  return url.toString();
}

/** Normalise a merchant-typed website or handle ("instagram.com/shop") for display and the chat message. */
export function normaliseMerchantUrl(value: string): string | null {
  const trimmed = value.trim();
  if (trimmed === "") return null;
  if (/\s/.test(trimmed)) return null;
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
  const safe = safeExternalUrl(withScheme);
  if (!safe) return null;
  const host = new URL(safe).hostname;
  if (!host.includes(".")) return null;
  return trimmed;
}
