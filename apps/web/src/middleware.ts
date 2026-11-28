import { NextResponse, type NextRequest } from "next/server";
import { getApiOrigin } from "@/lib/config";
import { buildCsp, newNonce } from "@/lib/csp";

/**
 * Per-request CSP nonce. Next.js reads the nonce from the request's CSP header and applies it to its own
 * framework scripts, so the app ships no un-nonced inline script.
 */
export function middleware(request: NextRequest): NextResponse {
  const nonce = newNonce();
  const csp = buildCsp({
    nonce,
    apiOrigin: getApiOrigin(),
    dev: process.env.NODE_ENV !== "production",
  });

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp);

  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Referrer-Policy", "no-referrer");
  response.headers.set("X-Content-Type-Options", "nosniff");
  response.headers.set("X-Frame-Options", "DENY");
  response.headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()");
  response.headers.set("Cross-Origin-Opener-Policy", "same-origin");
  return response;
}

export const config = {
  matcher: [
    {
      source: "/((?!_next/static|_next/image|favicon.ico|healthz).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
