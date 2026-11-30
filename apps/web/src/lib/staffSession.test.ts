import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeStaffJwt } from "@/testing/reviewFixtures";
import { clearStaffSession, decodeStaffToken, hasRole, loadStaffSession, saveStaffToken } from "./staffSession";
import { DEV_STAFF_TENANT_ID, fetchDevStaffToken, isDevStaffLoginEnabled } from "./devStaffLogin";

const NOW = Date.parse("2026-11-30T12:00:00Z");
const exp = NOW / 1000 + 900;

describe("decodeStaffToken (display only)", () => {
  it("reads sub, roles and expiry", () => {
    const session = decodeStaffToken(fakeStaffJwt({ sub: "idp|analyst-0001", roles: ["analyst"], exp }), NOW);
    expect(session).toMatchObject({ subject: "idp|analyst-0001", roles: ["analyst"], expiresAt: exp * 1000 });
  });

  it("accepts the namespaced roles claim and space-separated roles", () => {
    const session = decodeStaffToken(
      fakeStaffJwt({ sub: "s1", "https://onboardkit.example/roles": "analyst senior_analyst", exp }),
      NOW,
    );
    expect(session?.roles).toEqual(["analyst", "senior_analyst"]);
  });

  it("rejects malformed, expired and email-subject tokens", () => {
    expect(decodeStaffToken("not-a-jwt", NOW)).toBeNull();
    expect(decodeStaffToken("a.%%%.c", NOW)).toBeNull();
    expect(decodeStaffToken(fakeStaffJwt({ sub: "s1", roles: [], exp: NOW / 1000 - 1 }), NOW)).toBeNull();
    expect(decodeStaffToken(fakeStaffJwt({ sub: "someone@example.com", roles: [], exp }), NOW)).toBeNull();
    expect(decodeStaffToken(fakeStaffJwt({ roles: [], exp }), NOW)).toBeNull();
  });
});

describe("hasRole", () => {
  const analyst = decodeStaffToken(fakeStaffJwt({ sub: "a", roles: ["analyst"], exp }), NOW);
  const senior = decodeStaffToken(fakeStaffJwt({ sub: "s", roles: ["senior_analyst"], exp }), NOW);
  const admin = decodeStaffToken(fakeStaffJwt({ sub: "p", roles: ["platform_admin"], exp }), NOW);
  it("treats senior_analyst as including analyst", () => {
    expect(hasRole(senior, "analyst")).toBe(true);
    expect(hasRole(senior, "senior_analyst")).toBe(true);
    expect(hasRole(analyst, "senior_analyst")).toBe(false);
    expect(hasRole(admin, "analyst")).toBe(false);
    expect(hasRole(null, "analyst")).toBe(false);
  });
});

describe("staff session storage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the token in sessionStorage only and clears it", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", {
      sessionStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => void store.set(k, v),
        removeItem: (k: string) => void store.delete(k),
      },
    });
    const token = fakeStaffJwt({ sub: "idp|analyst-0001", roles: ["analyst"], exp: Date.now() / 1000 + 600 });
    expect(saveStaffToken(token)?.subject).toBe("idp|analyst-0001");
    expect(loadStaffSession()?.token).toBe(token);
    clearStaffSession();
    expect(loadStaffSession()).toBeNull();
    expect(saveStaffToken("garbage")).toBeNull();
    expect(store.size).toBe(0);
  });
});

describe("dev staff sign-in gate", () => {
  it("is enabled only for ENV=local|test", () => {
    expect(isDevStaffLoginEnabled({ ENV: "local" })).toBe(true);
    expect(isDevStaffLoginEnabled({ ENV: "TEST" })).toBe(true);
    expect(isDevStaffLoginEnabled({ ENV: "sandbox" })).toBe(false);
    expect(isDevStaffLoginEnabled({ ENV: "prod" })).toBe(false);
    expect(isDevStaffLoginEnabled({})).toBe(false);
  });

  it("posts sub, role and the dev tenant to the dev issuer and returns the token", async () => {
    const fetchImpl = vi.fn(async () =>
      new Response(JSON.stringify({ access_token: "x".repeat(40), token_type: "Bearer" }), { status: 200 }),
    );
    const token = await fetchDevStaffToken("http://api.test.invalid", "idp|analyst-0001", "senior_analyst", fetchImpl as unknown as typeof fetch);
    expect(token).toBe("x".repeat(40));
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test.invalid/dev-oidc/token");
    // Matches the API's DevTokenRequest (extra fields are rejected); without a tenant the token resolves to none.
    expect(JSON.parse(String(init.body))).toEqual({
      sub: "idp|analyst-0001",
      roles: ["senior_analyst"],
      tenant_id: DEV_STAFF_TENANT_ID,
    });
    expect(DEV_STAFF_TENANT_ID).toMatch(/^ten_[a-z0-9-]{1,64}$/);
    expect((init.headers as Record<string, string>)["Idempotency-Key"]).toMatch(/.{16,}/);
  });

  it("reports 404 when the API has no dev issuer", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ code: "not_found" }), { status: 404 }));
    await expect(
      fetchDevStaffToken("http://api.test.invalid", "a", "analyst", fetchImpl as unknown as typeof fetch),
    ).rejects.toMatchObject({ status: 404, code: "not_found" });
  });
});
