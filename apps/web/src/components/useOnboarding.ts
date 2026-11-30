"use client";

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { ApiError, createApiClient, createSessionOnce, newIdempotencyKey } from "@/api/client";
import type { ClaimStatus, ProfileEdits } from "@/api/types";
import {
  caseReducer,
  initialCaseState,
  isTerminalCheckStatus,
  parseStreamEvent,
  type CaseState,
} from "@/lib/caseReducer";
import { connectSse, type SseConnection } from "@/lib/sse";
import { clearSession, loadSession, saveSession } from "@/lib/session";
import { t, tDynamic } from "@/i18n/messages";

export type Phase = "start" | "loading" | "ready" | "missingSession" | "loadError";
export type ConnectionState = "idle" | "connecting" | "open" | "reconnecting" | "stopped";
export type ConfirmResult = "ok" | "conflict" | "invalid" | "error";
export type ClaimResult = ClaimStatus | "invalid" | "error";
export type AppealResult = "ok" | "claim_required" | "closed" | "limit" | "unavailable" | "invalid" | "error";

const REFRESH_DEBOUNCE_MS = 150;

export interface Onboarding {
  readonly phase: Phase;
  readonly state: CaseState;
  readonly connection: ConnectionState;
  readonly announcement: string;
  start(description: string, url: string | null): Promise<boolean>;
  sendMessage(text: string): Promise<void>;
  retryMessage(localId: string): Promise<void>;
  confirm(edits?: ProfileEdits): Promise<ConfirmResult>;
  claim(email: string): Promise<ClaimResult>;
  submitAppeal(statement: string, idempotencyKey: string): Promise<AppealResult>;
  reload(): void;
}

export function useOnboarding(apiBaseUrl: string, initialCaseId: string | null): Onboarding {
  const api = useMemo(() => createApiClient(apiBaseUrl), [apiBaseUrl]);
  const [state, dispatch] = useReducer(caseReducer, initialCaseState);
  const [caseId, setCaseId] = useState<string | null>(initialCaseId);
  const [phase, setPhase] = useState<Phase>(initialCaseId ? "loading" : "start");
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const [announcement, setAnnouncement] = useState("");
  const [reloadCount, setReloadCount] = useState(0);
  const tokenRef = useRef<string | null>(null);
  const startKeyRef = useRef<string | null>(null);
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  // Resume: load the tab's session token and the case snapshot.
  useEffect(() => {
    if (!initialCaseId) return;
    const stored = loadSession(initialCaseId);
    if (!stored) {
      setPhase("missingSession");
      return;
    }
    tokenRef.current = stored.token;
    dispatch({ type: "reset", caseId: initialCaseId });
    const controller = new AbortController();
    setPhase("loading");
    api
      .getCase(initialCaseId, stored.token, controller.signal)
      .then((view) => {
        dispatch({ type: "hydrated", view });
        setPhase("ready");
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && (error.status === 401 || error.status === 404)) {
          clearSession(initialCaseId);
          setPhase("missingSession");
          return;
        }
        setPhase("loadError");
      });
    return () => controller.abort();
  }, [api, initialCaseId, reloadCount]);

  // Live event stream. Replays from the start of the case on each page load (rebuilds the transcript), then
  // resumes with Last-Event-ID on reconnects.
  useEffect(() => {
    if (!caseId || phase !== "ready") return;
    let connectionHandle: SseConnection | null = connectSse({
      url: `${apiBaseUrl}/v1/cases/${encodeURIComponent(caseId)}/events`,
      headers: (): Record<string, string> =>
        tokenRef.current ? { Authorization: `Bearer ${tokenRef.current}` } : {},
      onMessage: (message) => {
        const event = parseStreamEvent(message.event, message.data);
        if (event && event.case_id === caseId) dispatch({ type: "event", event });
      },
      onStateChange: (next) => {
        if (next === "closed") return;
        setConnection(next);
      },
      onFatal: (status) => {
        setConnection("stopped");
        if (status === 401 || status === 404) {
          clearSession(caseId);
        }
      },
    });

    const wake = (): void => {
      if (document.visibilityState === "visible") connectionHandle?.reconnectNow();
    };
    window.addEventListener("online", wake);
    document.addEventListener("visibilitychange", wake);
    return () => {
      window.removeEventListener("online", wake);
      document.removeEventListener("visibilitychange", wake);
      connectionHandle?.close();
      connectionHandle = null;
    };
  }, [apiBaseUrl, caseId, phase]);

  // Re-read the snapshot when an event says so (coalesced, so a full replay triggers one fetch).
  useEffect(() => {
    if (state.refreshRequests === 0 || !caseId || !tokenRef.current) return;
    const token = tokenRef.current;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api
        .getCase(caseId, token, controller.signal)
        .then((view) => dispatch({ type: "hydrated", view }))
        .catch(() => {
          // Non-fatal: the next event or a reconnect will trigger another refresh.
        });
    }, REFRESH_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [api, caseId, state.refreshRequests]);

  // Screen-reader announcements for state changes outside the chat log.
  const previous = useRef<CaseState>(initialCaseState);
  useEffect(() => {
    const before = previous.current;
    previous.current = state;
    if (before.caseId !== state.caseId) return;
    const notes: string[] = [];
    if (state.profile && state.status === "awaiting_confirmation" && before.status !== "awaiting_confirmation") {
      notes.push(t("announce.draftReady"));
    }
    if (state.status === "verifying" && before.status !== "verifying") notes.push(t("announce.confirmed"));
    for (const [name, check] of Object.entries(state.checks)) {
      const old = before.checks[name];
      if (isTerminalCheckStatus(check.status) && old?.status !== check.status) {
        notes.push(
          t("announce.checkDone", {
            check: tDynamic(`checks.name.${name}`, "checks.name.other"),
            status: tDynamic(`checks.status.${check.status}`, "checks.status.pending"),
          }),
        );
      }
    }
    if (state.decision && !before.decision) notes.push(t("announce.decided"));
    if (state.payment?.status === "link_created" && before.payment?.status !== "link_created") {
      notes.push(t("announce.paymentLink"));
    }
    if (state.status === "live" && before.status !== "live") notes.push(t("announce.live"));
    if (state.appeal && !before.appeal && state.appeal.status === "open") notes.push(t("announce.appealOpened"));
    if (
      state.appeal &&
      before.appeal &&
      state.appeal.statements_submitted > before.appeal.statements_submitted
    ) {
      notes.push(t("announce.appealReceived"));
    }
    if (state.appeal?.status === "decided" && before.appeal?.status !== "decided") {
      notes.push(t("announce.appealDecided"));
    }
    if (notes.length > 0) setAnnouncement(notes.join(" "));
  }, [state]);

  const postMessage = useCallback(
    async (id: string, localId: string, text: string, key: string): Promise<void> => {
      const token = tokenRef.current;
      if (!token) {
        dispatch({ type: "merchantMessageFailed", localId });
        return;
      }
      try {
        await api.postMessage(id, token, text, key);
        dispatch({ type: "merchantMessageSent", localId });
      } catch {
        dispatch({ type: "merchantMessageFailed", localId });
      }
    },
    [api],
  );

  const sendMessageTo = useCallback(
    async (id: string, text: string): Promise<void> => {
      const localId = `local:${newIdempotencyKey()}`;
      const key = newIdempotencyKey();
      dispatch({ type: "merchantMessageQueued", localId, text, idempotencyKey: key });
      await postMessage(id, localId, text, key);
    },
    [postMessage],
  );

  const start = useCallback(
    async (description: string, url: string | null): Promise<boolean> => {
      startKeyRef.current ??= newIdempotencyKey();
      let session;
      try {
        session = await createSessionOnce(api, startKeyRef.current, "en-US");
      } catch {
        return false;
      }
      startKeyRef.current = null;
      tokenRef.current = session.session_token;
      saveSession(session.case_id, { token: session.session_token, expiresAt: session.expires_at });
      dispatch({ type: "reset", caseId: session.case_id });
      setCaseId(session.case_id);
      setPhase("ready");
      window.history.replaceState(null, "", `/c/${encodeURIComponent(session.case_id)}`);
      const text = url ? `${description}\n${url}` : description;
      await sendMessageTo(session.case_id, text);
      return true;
    },
    [api, sendMessageTo],
  );

  const sendMessage = useCallback(
    async (text: string): Promise<void> => {
      if (!caseId) return;
      await sendMessageTo(caseId, text);
    },
    [caseId, sendMessageTo],
  );

  const retryMessage = useCallback(
    async (localId: string): Promise<void> => {
      const message = stateRef.current.messages.find((m) => m.id === localId);
      if (!caseId || !message?.idempotencyKey) return;
      dispatch({ type: "merchantMessageRetrying", localId });
      await postMessage(caseId, localId, message.text, message.idempotencyKey);
    },
    [caseId, postMessage],
  );

  const confirm = useCallback(
    async (edits?: ProfileEdits): Promise<ConfirmResult> => {
      const token = tokenRef.current;
      if (!caseId || !token) return "error";
      try {
        const accepted = await api.confirmProfile(
          caseId,
          token,
          stateRef.current.profileRevision,
          edits && Object.keys(edits).length > 0 ? edits : undefined,
          newIdempotencyKey(),
        );
        dispatch({ type: "confirmAccepted", profileRevision: accepted.profile_revision });
        return "ok";
      } catch (error) {
        if (error instanceof ApiError && error.code === "profile_revision_conflict") {
          try {
            dispatch({ type: "hydrated", view: await api.getCase(caseId, token) });
          } catch {
            // ignore; the stream will catch up
          }
          return "conflict";
        }
        if (error instanceof ApiError && error.code === "validation_failed") return "invalid";
        return "error";
      }
    },
    [api, caseId],
  );

  const claim = useCallback(
    async (email: string): Promise<ClaimResult> => {
      const token = tokenRef.current;
      if (!caseId || !token) return "error";
      try {
        const status = await api.claimCase(caseId, token, email, newIdempotencyKey());
        if (status === "claimed") dispatch({ type: "claimed" });
        return status;
      } catch (error) {
        if (error instanceof ApiError && error.code === "validation_failed") return "invalid";
        return "error";
      }
    },
    [api, caseId],
  );

  /**
   * Add the merchant's statement to the open appeal. The statement is free text that may contain personal data: it
   * goes straight to the API and is never stored in the reducer, logged or announced. The caller keeps the
   * Idempotency-Key for retries of the same text.
   */
  const submitAppeal = useCallback(
    async (statement: string, idempotencyKey: string): Promise<AppealResult> => {
      const token = tokenRef.current;
      if (!caseId || !token) return "error";
      try {
        const accepted = await api.submitAppeal(caseId, token, statement, idempotencyKey);
        dispatch({ type: "appealSubmitted", appeal: accepted.appeal });
        return "ok";
      } catch (error) {
        if (!(error instanceof ApiError)) return "error";
        switch (error.code) {
          case "claim_required":
            return "claim_required";
          case "appeal_closed":
            return "closed";
          case "appeal_statement_limit_reached":
            return "limit";
          case "appeal_not_available":
            return "unavailable";
          case "validation_failed":
          case "payload_too_large":
            return "invalid";
          default:
            return "error";
        }
      }
    },
    [api, caseId],
  );

  const reload = useCallback(() => setReloadCount((n) => n + 1), []);

  return {
    phase,
    state,
    connection,
    announcement,
    start,
    sendMessage,
    retryMessage,
    confirm,
    claim,
    submitAppeal,
    reload,
  };
}
