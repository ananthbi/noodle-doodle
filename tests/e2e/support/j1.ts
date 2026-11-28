/**
 * Synthetic J1 merchant (US sole-prop candle maker). No real personal data.
 *
 * The sentinels below are also grepped for in the compose service logs by .github/workflows/e2e.yml
 * ("No PII in service logs"), so keep them distinctive and keep that step in sync if they change.
 */
export const J1_DESCRIPTION =
  "I make soy candles and sell on Instagram and at the farmers market. It's just me.";
export const J1_HANDLE = "instagram.com/mayaslowburn";
export const J1_EMAIL = "maya.e2e-j1@example.test";

/** Strings that must never show up in browser console output or service logs. */
export const PII_SENTINELS = [J1_EMAIL, J1_DESCRIPTION, "farmers market"] as const;

export const J1_REQUIRED_CHECKS = ["identity", "sanctions", "web_presence", "tax_id"] as const;
