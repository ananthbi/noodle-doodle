export const dynamic = "force-dynamic";

/** Liveness probe for compose / Fly. Same shape as the API's `Health` schema. */
export function GET(): Response {
  return Response.json(
    { status: "ok", service: "web", version: process.env.npm_package_version ?? "0.1.0" },
    { headers: { "Cache-Control": "no-store" } },
  );
}
