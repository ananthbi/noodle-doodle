/**
 * Fetch-based Server-Sent Events client.
 *
 * Native `EventSource` cannot send an `Authorization` header and the API refuses tokens in query strings
 * (openapi.yaml, `streamCaseEvents`), so this module re-implements the EventSource semantics we need:
 * - the WHATWG event-stream parser (id / event / data / retry fields, comments, CR/LF/CRLF line endings, BOM);
 * - automatic reconnect that sends `Last-Event-ID` with the last processed id;
 * - the server-provided `retry:` delay, capped exponential backoff with jitter, and `Retry-After` on 429/503;
 * - fatal stop on 204 and on non-retryable 4xx (e.g. 401 / 404).
 *
 * Event payloads are never logged.
 */

export interface SseMessage {
  /** The stream's last event id at dispatch time (the `id:` of this or an earlier message). */
  readonly lastEventId: string | undefined;
  /** The `event:` field, or `"message"` when absent. */
  readonly event: string;
  /** The joined `data:` lines. */
  readonly data: string;
}

/** Incremental WHATWG event-stream parser. Feed decoded text chunks; get dispatched messages back. */
export class SseParser {
  private buffer = "";
  private dataLines: string[] = [];
  private eventType = "";
  private lastEventIdBuffer: string | undefined;
  private started = false;
  /** Set when the stream sent a valid `retry:` field (milliseconds). */
  retryMs: number | undefined;

  constructor(initialLastEventId?: string) {
    this.lastEventIdBuffer = initialLastEventId;
  }

  get lastEventId(): string | undefined {
    return this.lastEventIdBuffer;
  }

  feed(chunk: string): SseMessage[] {
    let text = chunk;
    if (!this.started && text.length > 0) {
      this.started = true;
      if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
    }
    this.buffer += text;
    const out: SseMessage[] = [];

    let start = 0;
    for (let i = 0; i < this.buffer.length; i++) {
      const ch = this.buffer[i];
      if (ch !== "\n" && ch !== "\r") continue;
      // A trailing CR may be the first half of a CRLF split across chunks: wait for more input.
      if (ch === "\r" && i === this.buffer.length - 1) break;
      const line = this.buffer.slice(start, i);
      if (ch === "\r" && this.buffer[i + 1] === "\n") i++;
      start = i + 1;
      const message = this.processLine(line);
      if (message) out.push(message);
    }
    this.buffer = this.buffer.slice(start);
    return out;
  }

  private processLine(line: string): SseMessage | undefined {
    if (line === "") return this.dispatch();
    if (line.startsWith(":")) return undefined;

    const colon = line.indexOf(":");
    let field: string;
    let value: string;
    if (colon === -1) {
      field = line;
      value = "";
    } else {
      field = line.slice(0, colon);
      value = line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
    }

    switch (field) {
      case "data":
        this.dataLines.push(value);
        break;
      case "event":
        this.eventType = value;
        break;
      case "id":
        if (!value.includes("\u0000")) this.lastEventIdBuffer = value === "" ? undefined : value;
        break;
      case "retry":
        if (/^\d+$/.test(value)) this.retryMs = Number.parseInt(value, 10);
        break;
      default:
        break;
    }
    return undefined;
  }

  private dispatch(): SseMessage | undefined {
    const hasData = this.dataLines.length > 0;
    const message: SseMessage = {
      lastEventId: this.lastEventIdBuffer,
      event: this.eventType === "" ? "message" : this.eventType,
      data: this.dataLines.join("\n"),
    };
    this.dataLines = [];
    this.eventType = "";
    return hasData ? message : undefined;
  }
}

export type SseConnectionState = "connecting" | "open" | "reconnecting" | "closed";

export interface SseConnectOptions {
  url: string;
  /** Called before every (re)connect, so a refreshed token is picked up. */
  headers?: () => Record<string, string>;
  /** Resume point for the first connection. */
  lastEventId?: string;
  onMessage: (message: SseMessage) => void;
  onStateChange?: (state: SseConnectionState, info?: { attempt: number; delayMs: number }) => void;
  /** The server refused the stream with a non-retryable status; no reconnect will happen. */
  onFatal?: (status: number) => void;
  fetchImpl?: typeof fetch;
  /** Default reconnection delay before the server sends `retry:` (EventSource uses ~3 s). */
  initialRetryMs?: number;
  maxRetryMs?: number;
  /** Injected for deterministic tests. Returns [0, 1). */
  random?: () => number;
}

export interface SseConnection {
  close(): void;
  /** Skip any pending backoff and reconnect now (e.g. on `online` or tab visibility). */
  reconnectNow(): void;
  readonly lastEventId: string | undefined;
}

const RETRYABLE_STATUS = new Set([408, 425, 429, 500, 502, 503, 504]);

function parseRetryAfter(value: string | null): number | undefined {
  if (!value) return undefined;
  if (/^\d+$/.test(value.trim())) return Number.parseInt(value.trim(), 10) * 1000;
  return undefined;
}

export function connectSse(options: SseConnectOptions): SseConnection {
  const fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const maxRetryMs = options.maxRetryMs ?? 30_000;
  const random = options.random ?? Math.random;

  let retryMs = options.initialRetryMs ?? 3_000;
  let lastEventId = options.lastEventId;
  let attempt = 0;
  let closed = false;
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let wakeUp: (() => void) | undefined;

  const setState = (state: SseConnectionState, info?: { attempt: number; delayMs: number }): void => {
    options.onStateChange?.(state, info);
  };

  const sleep = (ms: number): Promise<void> =>
    new Promise((resolve) => {
      wakeUp = () => {
        if (timer !== undefined) clearTimeout(timer);
        timer = undefined;
        wakeUp = undefined;
        resolve();
      };
      timer = setTimeout(() => wakeUp?.(), ms);
    });

  const backoffDelay = (minimumMs?: number): number => {
    const exp = Math.min(maxRetryMs, retryMs * 2 ** Math.max(0, attempt - 1));
    // "Equal jitter": between half and the full exponential delay.
    const jittered = Math.round(exp / 2 + (exp / 2) * random());
    return Math.max(jittered, minimumMs ?? 0);
  };

  /** Returns a minimum delay hint (ms) for the next reconnect, or "stop". */
  const runOnce = async (): Promise<number | "stop" | undefined> => {
    controller = new AbortController();
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      "Cache-Control": "no-store",
      ...(options.headers?.() ?? {}),
    };
    if (lastEventId !== undefined) headers["Last-Event-ID"] = lastEventId;

    let response: Response;
    try {
      response = await fetchImpl(options.url, {
        method: "GET",
        headers,
        cache: "no-store",
        credentials: "omit",
        signal: controller.signal,
      });
    } catch {
      return undefined;
    }

    if (response.status === 204) {
      return "stop";
    }
    if (!response.ok) {
      if (RETRYABLE_STATUS.has(response.status)) {
        return parseRetryAfter(response.headers.get("Retry-After"));
      }
      options.onFatal?.(response.status);
      return "stop";
    }
    const contentType = response.headers.get("Content-Type") ?? "";
    if (!contentType.toLowerCase().startsWith("text/event-stream") || !response.body) {
      options.onFatal?.(response.status);
      return "stop";
    }

    setState("open");
    attempt = 0;
    const parser = new SseParser(lastEventId);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        for (const message of parser.feed(value)) {
          lastEventId = message.lastEventId;
          attempt = 0;
          if (closed) return "stop";
          options.onMessage(message);
        }
        // id-only blocks still advance the resume point.
        lastEventId = parser.lastEventId;
        if (parser.retryMs !== undefined) retryMs = parser.retryMs;
      }
    } catch {
      // Network drop mid-stream: fall through to reconnect.
    } finally {
      reader.releaseLock();
    }
    return undefined;
  };

  const loop = async (): Promise<void> => {
    setState("connecting");
    while (!closed) {
      const result = await runOnce();
      if (closed || result === "stop") break;
      attempt += 1;
      const delayMs = backoffDelay(result);
      setState("reconnecting", { attempt, delayMs });
      await sleep(delayMs);
    }
    setState("closed");
  };

  void loop();

  return {
    close() {
      if (closed) return;
      closed = true;
      controller?.abort();
      wakeUp?.();
    },
    reconnectNow() {
      wakeUp?.();
    },
    get lastEventId() {
      return lastEventId;
    },
  };
}
