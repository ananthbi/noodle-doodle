import { describe, expect, it, vi } from "vitest";
import { connectSse, SseParser, type SseMessage } from "./sse";

describe("SseParser", () => {
  it("parses id, event and data fields and dispatches on a blank line", () => {
    const parser = new SseParser();
    const out = parser.feed('id: 7\nevent: agent.message\ndata: {"a":1}\n\n');
    expect(out).toEqual([{ lastEventId: "7", event: "agent.message", data: '{"a":1}' }]);
    expect(parser.lastEventId).toBe("7");
  });

  it("joins multi-line data with newlines and defaults the event name to message", () => {
    const out = new SseParser().feed("data: one\ndata: two\n\n");
    expect(out).toEqual([{ lastEventId: undefined, event: "message", data: "one\ntwo" }]);
  });

  it("ignores comments (keepalives) and unknown fields", () => {
    const out = new SseParser().feed(": keepalive\nfoo: bar\ndata: x\n\n: keepalive\n\n");
    expect(out).toHaveLength(1);
    expect(out[0]?.data).toBe("x");
  });

  it("handles CRLF, CR and LF line endings", () => {
    const parser = new SseParser();
    const out = parser.feed("data: a\r\n\r\ndata: b\r\rdata: c\n\n");
    expect(out.map((m) => m.data)).toEqual(["a", "b", "c"]);
  });

  it("reassembles lines split across chunks, including a CRLF split in the middle", () => {
    const parser = new SseParser();
    const messages: SseMessage[] = [];
    for (const chunk of ["id: 4", "2\r", "\ndata: hel", "lo\r", "\n", "\r\n"]) {
      messages.push(...parser.feed(chunk));
    }
    expect(messages).toEqual([{ lastEventId: "42", event: "message", data: "hello" }]);
  });

  it("strips a leading byte-order mark only at stream start", () => {
    const parser = new SseParser();
    const out = parser.feed("\ufeffdata: x\n\n");
    expect(out[0]?.data).toBe("x");
  });

  it("does not dispatch blocks without data but still advances the last event id", () => {
    const parser = new SseParser("1");
    expect(parser.feed("id: 9\n\n")).toEqual([]);
    expect(parser.lastEventId).toBe("9");
  });

  it("keeps the last event id across messages that omit id", () => {
    const parser = new SseParser();
    const out = parser.feed("id: 3\ndata: a\n\ndata: b\n\n");
    expect(out.map((m) => m.lastEventId)).toEqual(["3", "3"]);
  });

  it("ignores id values containing NULL and accepts fields with no space after the colon", () => {
    const parser = new SseParser("5");
    const out = parser.feed("id: bad\u0000id\ndata:raw\n\n");
    expect(out).toEqual([{ lastEventId: "5", event: "message", data: "raw" }]);
  });

  it("treats a field name without a colon as an empty value", () => {
    const out = new SseParser().feed("data\n\n");
    expect(out).toEqual([{ lastEventId: undefined, event: "message", data: "" }]);
  });

  it("parses retry only when it is all digits", () => {
    const parser = new SseParser();
    parser.feed("retry: 2500\n\n");
    expect(parser.retryMs).toBe(2500);
    parser.feed("retry: 1e3\n\n");
    expect(parser.retryMs).toBe(2500);
  });
});

// ---------------------------------------------------------------------------------------------- connectSse

const encoder = new TextEncoder();

function sseResponse(chunks: string[], init: ResponseInit = {}): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream; charset=utf-8" },
    ...init,
  });
}

/** A stream that stays open until the request is aborted. */
function hangingResponse(signal: AbortSignal | null | undefined, chunks: string[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      signal?.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")));
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

async function waitFor(condition: () => boolean, timeoutMs = 2000): Promise<void> {
  const start = Date.now();
  while (!condition()) {
    if (Date.now() - start > timeoutMs) throw new Error("timed out waiting for condition");
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
}

function headerOf(init: RequestInit | undefined, name: string): string | undefined {
  const headers = (init?.headers ?? {}) as Record<string, string>;
  return headers[name];
}

describe("connectSse", () => {
  it("sends the Authorization header and delivers parsed messages", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) =>
      hangingResponse(init?.signal, ['id: 1\nevent: case.created\ndata: {"x":1}\n\n']),
    );
    const received: SseMessage[] = [];
    const states: string[] = [];
    const connection = connectSse({
      url: "http://api.test/v1/cases/c/events",
      headers: () => ({ Authorization: "Bearer token-abc" }),
      onMessage: (m) => received.push(m),
      onStateChange: (s) => states.push(s),
      fetchImpl,
    });

    await waitFor(() => received.length === 1);
    expect(received[0]).toEqual({ lastEventId: "1", event: "case.created", data: '{"x":1}' });
    const init = fetchImpl.mock.calls[0]?.[1];
    expect(headerOf(init, "Authorization")).toBe("Bearer token-abc");
    expect(headerOf(init, "Accept")).toBe("text/event-stream");
    expect(headerOf(init, "Last-Event-ID")).toBeUndefined();
    expect(init?.credentials).toBe("omit");
    expect(connection.lastEventId).toBe("1");

    connection.close();
    await waitFor(() => states.includes("closed"));
    expect(states.slice(0, 2)).toEqual(["connecting", "open"]);
  });

  it("reconnects after the stream ends and resumes with Last-Event-ID", async () => {
    let call = 0;
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) => {
      call += 1;
      if (call === 1) return sseResponse(["id: 5\ndata: a\n\n", "id: 6\ndata: b\n\n"]);
      return hangingResponse(init?.signal, ["id: 7\ndata: c\n\n"]);
    });
    const received: string[] = [];
    const reconnects: { attempt: number; delayMs: number }[] = [];
    const connection = connectSse({
      url: "http://api.test/events",
      onMessage: (m) => received.push(m.data),
      onStateChange: (state, info) => {
        if (state === "reconnecting" && info) reconnects.push(info);
      },
      fetchImpl,
      initialRetryMs: 5,
      random: () => 0,
    });

    await waitFor(() => received.length === 3);
    expect(received).toEqual(["a", "b", "c"]);
    expect(headerOf(fetchImpl.mock.calls[1]?.[1], "Last-Event-ID")).toBe("6");
    expect(reconnects).toEqual([{ attempt: 1, delayMs: 3 }]); // equal jitter: 5/2 + 0, rounded
    connection.close();
  });

  it("uses the initial Last-Event-ID on the first request", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) => hangingResponse(init?.signal, []));
    const connection = connectSse({ url: "http://api.test/events", lastEventId: "12", onMessage: () => {}, fetchImpl });
    await waitFor(() => fetchImpl.mock.calls.length === 1);
    expect(headerOf(fetchImpl.mock.calls[0]?.[1], "Last-Event-ID")).toBe("12");
    connection.close();
  });

  it("honours the server retry field for the next reconnect delay", async () => {
    let call = 0;
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) => {
      call += 1;
      if (call === 1) return sseResponse(["retry: 40\n\n"]);
      return hangingResponse(init?.signal, []);
    });
    const delays: number[] = [];
    const connection = connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onStateChange: (state, info) => {
        if (state === "reconnecting" && info) delays.push(info.delayMs);
      },
      fetchImpl,
      initialRetryMs: 5,
      random: () => 1,
    });
    await waitFor(() => fetchImpl.mock.calls.length === 2);
    expect(delays).toEqual([40]);
    connection.close();
  });

  it("backs off exponentially on network errors, capped at maxRetryMs", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      throw new TypeError("network down");
    });
    const delays: number[] = [];
    const connection = connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onStateChange: (state, info) => {
        if (state === "reconnecting" && info) delays.push(info.delayMs);
      },
      fetchImpl,
      initialRetryMs: 2,
      maxRetryMs: 8,
      random: () => 1,
    });
    await waitFor(() => delays.length >= 4);
    connection.close();
    expect(delays.slice(0, 4)).toEqual([2, 4, 8, 8]);
  });

  it("stops without reconnecting on 401 and reports it as fatal", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 401 }));
    const fatal: number[] = [];
    const states: string[] = [];
    connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onFatal: (status) => fatal.push(status),
      onStateChange: (s) => states.push(s),
      fetchImpl,
      initialRetryMs: 1,
    });
    await waitFor(() => states.includes("closed"));
    expect(fatal).toEqual([401]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("stops on 204 No Content without reporting a fatal error", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 204 }));
    const fatal: number[] = [];
    const states: string[] = [];
    connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onFatal: (s) => fatal.push(s),
      onStateChange: (s) => states.push(s),
      fetchImpl,
    });
    await waitFor(() => states.includes("closed"));
    expect(fatal).toEqual([]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("retries 503 and respects Retry-After as a minimum delay", async () => {
    let call = 0;
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) => {
      call += 1;
      if (call === 1) return new Response(null, { status: 503, headers: { "Retry-After": "0" } });
      return hangingResponse(init?.signal, ["data: ok\n\n"]);
    });
    const received: string[] = [];
    const connection = connectSse({
      url: "http://api.test/events",
      onMessage: (m) => received.push(m.data),
      fetchImpl,
      initialRetryMs: 1,
    });
    await waitFor(() => received.length === 1);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    connection.close();
  });

  it("treats a non-event-stream 200 response as fatal", async () => {
    const fetchImpl = vi.fn<typeof fetch>(
      async () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
    );
    const fatal: number[] = [];
    const states: string[] = [];
    connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onFatal: (s) => fatal.push(s),
      onStateChange: (s) => states.push(s),
      fetchImpl,
    });
    await waitFor(() => states.includes("closed"));
    expect(fatal).toEqual([200]);
  });

  it("close() during backoff stops further requests; reconnectNow() skips the wait", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      throw new TypeError("offline");
    });
    const states: string[] = [];
    const connection = connectSse({
      url: "http://api.test/events",
      onMessage: () => {},
      onStateChange: (s) => states.push(s),
      fetchImpl,
      initialRetryMs: 60_000,
      random: () => 1,
    });
    await waitFor(() => states.includes("reconnecting"));
    connection.reconnectNow();
    await waitFor(() => fetchImpl.mock.calls.length === 2);
    connection.close();
    await waitFor(() => states.includes("closed"));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("refreshes headers on every reconnect (picks up a new token)", async () => {
    let token = "first";
    let call = 0;
    const fetchImpl = vi.fn<typeof fetch>(async (_url, init) => {
      call += 1;
      if (call === 1) return sseResponse(["data: a\n\n"]);
      return hangingResponse(init?.signal, []);
    });
    const connection = connectSse({
      url: "http://api.test/events",
      headers: () => ({ Authorization: `Bearer ${token}` }),
      onMessage: () => {
        token = "second";
      },
      fetchImpl,
      initialRetryMs: 1,
    });
    await waitFor(() => fetchImpl.mock.calls.length === 2);
    expect(headerOf(fetchImpl.mock.calls[1]?.[1], "Authorization")).toBe("Bearer second");
    connection.close();
  });
});
