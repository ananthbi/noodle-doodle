import { describe, expect, it } from "vitest";
import { getApiBaseUrl, getApiOrigin } from "./config";
import { buildCsp, newNonce } from "./csp";
import { formatDuration, formatMoney, fromMinorUnits, toMinorUnits } from "./format";
import { normaliseMerchantUrl, safeExternalUrl } from "./safeUrl";
import { t } from "@/i18n/messages";

describe("safeExternalUrl", () => {
  it("allows only absolute http(s) URLs", () => {
    expect(safeExternalUrl("https://pay.test/approve?id=1")).toBe("https://pay.test/approve?id=1");
    expect(safeExternalUrl("http://localhost:8900/x")).toBe("http://localhost:8900/x");
    expect(safeExternalUrl("javascript:alert(1)")).toBeNull();
    expect(safeExternalUrl("JaVaScRiPt:alert(1)")).toBeNull();
    expect(safeExternalUrl("data:text/html,hi")).toBeNull();
    expect(safeExternalUrl("/relative")).toBeNull();
    expect(safeExternalUrl(null)).toBeNull();
  });
});

describe("normaliseMerchantUrl", () => {
  it("accepts bare handles and domains and rejects junk", () => {
    expect(normaliseMerchantUrl(" instagram.com/mayaslowburn ")).toBe("instagram.com/mayaslowburn");
    expect(normaliseMerchantUrl("https://shop.test")).toBe("https://shop.test");
    expect(normaliseMerchantUrl("")).toBeNull();
    expect(normaliseMerchantUrl("not a url")).toBeNull();
    expect(normaliseMerchantUrl("localhost")).toBeNull();
    expect(normaliseMerchantUrl("javascript:alert(1)")).toBeNull();
  });
});

describe("format", () => {
  it("formats minor units using the currency's fraction digits", () => {
    expect(formatMoney({ amount_minor: 100, currency: "USD" })).toBe("$1.00");
    expect(formatMoney({ amount_minor: 1500, currency: "JPY" })).toBe("¥1,500");
    expect(toMinorUnits(12.34, "USD")).toBe(1234);
    expect(fromMinorUnits({ amount_minor: 250000, currency: "CAD" })).toBe(2500);
  });

  it("formats TTFT durations", () => {
    expect(formatDuration(42)).toBe("42 s");
    expect(formatDuration(212.5)).toBe("3 min 33 s");
  });
});

describe("i18n t()", () => {
  it("fills placeholders as text and leaves unknown ones intact", () => {
    expect(t("live.ttft", { duration: "<b>1 s</b>" })).toBe("Time to first transaction: <b>1 s</b>");
    expect(t("decision.limit")).toBe("Monthly limit: {amount}");
  });
});

describe("config and CSP", () => {
  it("reads and sanitises NEXT_PUBLIC_API_URL", () => {
    expect(getApiBaseUrl({})).toBe("http://localhost:8000");
    expect(getApiBaseUrl({ NEXT_PUBLIC_API_URL: "https://api.sandbox.test/" })).toBe("https://api.sandbox.test");
    expect(getApiBaseUrl({ NEXT_PUBLIC_API_URL: "javascript:alert(1)" })).toBe("http://localhost:8000");
    expect(getApiOrigin({ NEXT_PUBLIC_API_URL: "https://api.sandbox.test/base" })).toBe("https://api.sandbox.test");
  });

  it("builds a production CSP without unsafe-inline or unsafe-eval", () => {
    const csp = buildCsp({ nonce: "abc", apiOrigin: "https://api.test", dev: false });
    expect(csp).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic'");
    expect(csp).toContain("connect-src 'self' https://api.test");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).not.toContain("unsafe-inline");
    expect(csp).not.toContain("unsafe-eval");
  });

  it("generates distinct base64 nonces", () => {
    const a = newNonce();
    expect(a).toMatch(/^[A-Za-z0-9+/]{22}==$/);
    expect(newNonce()).not.toBe(a);
  });
});
