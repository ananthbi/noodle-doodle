"use client";

import { forwardRef, useEffect, useRef, useState, type FormEvent } from "react";
import { t } from "@/i18n/messages";
import type { ChatMessage } from "@/lib/caseReducer";
import { card, focusRing, heading, input, primaryButton, secondaryButton } from "./ui";

interface Props {
  messages: readonly ChatMessage[];
  awaitingAgent: boolean;
  canReply: boolean;
  onSend: (text: string) => Promise<void>;
  onRetry: (localId: string) => Promise<void>;
}

/**
 * The transcript is a `role="log"` region (implicitly `aria-live="polite"`), so each streamed agent message is
 * announced once when appended. Text is rendered as React text nodes only, never as HTML.
 */
export const ChatPanel = forwardRef<HTMLHeadingElement, Props>(function ChatPanel(
  { messages, awaitingAgent, canReply, onSend, onRetry },
  headingRef,
) {
  const logRef = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState("");
  const stickToBottom = useRef(true);

  useEffect(() => {
    const log = logRef.current;
    if (log && stickToBottom.current) log.scrollTop = log.scrollHeight;
  }, [messages.length, awaitingAgent]);

  function onScroll() {
    const log = logRef.current;
    if (!log) return;
    stickToBottom.current = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (text === "") return;
    setDraft("");
    stickToBottom.current = true;
    await onSend(text);
  }

  return (
    <section aria-labelledby="chat-heading" className={`${card} flex flex-col`} data-testid="chat-panel">
      <h2 id="chat-heading" ref={headingRef} tabIndex={-1} className={heading}>
        {t("chat.heading")}
      </h2>
      <div
        ref={logRef}
        role="log"
        aria-labelledby="chat-heading"
        tabIndex={0}
        onScroll={onScroll}
        className={`mt-3 max-h-[28rem] min-h-40 overflow-y-auto rounded-lg bg-stone-50 p-3 ${focusRing}`}
        data-testid="chat-log"
      >
        <ol className="flex flex-col gap-3">
        {messages.length === 0 ? <li className="text-sm text-stone-700">{t("chat.empty")}</li> : null}
        {messages.map((message) => (
          <li
            key={message.id}
            data-testid="chat-message"
            data-role={message.role}
            data-delivery={message.delivery}
            className={
              message.role === "merchant"
                ? "max-w-[85%] self-end rounded-2xl rounded-br-sm bg-emerald-800 px-4 py-2 text-white"
                : "max-w-[85%] self-start rounded-2xl rounded-bl-sm bg-white px-4 py-2 text-stone-900 ring-1 ring-stone-300"
            }
          >
            <span className="sr-only">{message.role === "merchant" ? t("chat.you") : t("chat.agent")}: </span>
            <span className="whitespace-pre-wrap break-words">{message.text}</span>
            {message.delivery === "sending" ? (
              <span className="mt-1 block text-xs text-emerald-50">{t("chat.sending")}</span>
            ) : null}
            {message.delivery === "failed" ? (
              <span className="mt-2 flex items-center gap-2 text-sm">
                <span className="font-medium text-white">{t("chat.failed")}</span>
                <button
                  type="button"
                  onClick={() => void onRetry(message.id)}
                  className={`${secondaryButton} min-h-9 px-3 py-1 text-sm`}
                  data-testid="chat-retry"
                >
                  {t("chat.retry")}
                </button>
              </span>
            ) : null}
          </li>
        ))}
        </ol>
      </div>
      <p role="status" className="mt-2 min-h-6 text-sm text-stone-700" data-testid="chat-thinking">
        {awaitingAgent ? t("chat.thinking") : ""}
      </p>
      {canReply ? (
        <form onSubmit={handleSubmit} className="mt-2 flex gap-2" data-testid="chat-form">
          <label htmlFor="chat-input" className="sr-only">
            {t("chat.inputLabel")}
          </label>
          <input
            id="chat-input"
            type="text"
            value={draft}
            maxLength={4000}
            autoComplete="off"
            onChange={(e) => setDraft(e.target.value)}
            aria-describedby="chat-input-hint"
            placeholder={t("chat.inputHint")}
            className={input}
            data-testid="chat-input"
          />
          <span id="chat-input-hint" className="sr-only">
            {t("chat.inputHint")}
          </span>
          <button type="submit" className={primaryButton} data-testid="chat-send">
            {t("chat.send")}
          </button>
        </form>
      ) : null}
    </section>
  );
});
