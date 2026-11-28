import { describe, expect, it, vi } from "vitest";
import { ApiError, createSessionOnce } from "./client";
import type { Session } from "./types";

const SESSION = {
  case_id: "case_x",
  merchant_id: "mrc_x",
  event_cursor: "0",
  session_token: "tok",
  token_type: "Bearer",
  expires_at: "2026-01-01T00:00:00Z",
} as unknown as Session;

describe("createSessionOnce", () => {
  it("starts over with a fresh key when the token was already issued for this key", async () => {
    const createSession = vi
      .fn()
      .mockRejectedValueOnce(new ApiError(409, "session_already_issued"))
      .mockResolvedValueOnce(SESSION);
    const out = await createSessionOnce({ createSession }, "key-original-0000", "en-US", () => "key-fresh-00000000");
    expect(out).toBe(SESSION);
    expect(createSession.mock.calls).toEqual([
      ["key-original-0000", "en-US"],
      ["key-fresh-00000000", "en-US"],
    ]);
  });

  it("rethrows other errors without retrying", async () => {
    const createSession = vi.fn().mockRejectedValue(new ApiError(503, "dependency_unavailable"));
    await expect(createSessionOnce({ createSession }, "k".repeat(16), "en-US")).rejects.toThrow(ApiError);
    expect(createSession).toHaveBeenCalledTimes(1);
  });
});
