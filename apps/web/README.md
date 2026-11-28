# apps/web: OnboardKit merchant app (F-1, journey J1)

Next.js 15 App Router, TypeScript strict, Tailwind v4. Package manager: `npx --yes pnpm@9.15.0`.

| Script | What it does |
|---|---|
| `pnpm gen:api` | Regenerates `src/api/schema.d.ts` from `packages/contracts/openapi.yaml` (openapi-typescript) |
| `pnpm check:api` | Fails if the generated types are stale (CI drift gate) |
| `pnpm lint` / `pnpm typecheck` | ESLint (zero warnings) / `tsc --noEmit` |
| `pnpm test` | Vitest unit tests (SSE client, case reducer, helpers) |
| `pnpm build` / `pnpm start` | Production build (`output: "standalone"`) / server on port 3000 |
| `pnpm e2e` | Playwright web-only journeys with a stubbed API (run `pnpm exec playwright install chromium` once, after `pnpm build`) |

**Env:** `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`). It is read on the server at request time, so one
image works against any API origin; it also sets the CSP `connect-src`. Health: `GET /healthz`.

## Routes
- `/`: notice at collection (incl. automated-decision notice) → start form → chat, draft, claim, checks, decision,
  payment, live.
- `/c/{caseId}`: resume. Works in the tab that holds the session (token in `sessionStorage`); otherwise shows the
  `resume-missing` state until the magic-link verify flow exists.

## data-testid contract (stable; QA's tests/e2e depends on it)
| Step | Test ids |
|---|---|
| Notice | `privacy-notice`, `privacy-notice-automated`, `privacy-notice-draft` |
| Start | `start-step`, `start-form`, `start-description`, `start-url`, `start-submit`, `start-description-error`, `start-url-error`, `start-error` |
| Shell | `onboarding` (`data-phase`, `data-case-status`), `announcer`, `connection-status` (`data-state`) |
| Chat | `chat-panel`, `chat-log`, `chat-message` (`data-role`=agent/merchant, `data-delivery`), `chat-retry`, `chat-thinking`, `chat-form`, `chat-input`, `chat-send` |
| Draft profile | `profile-card` (`data-confirmed`), `profile-field-<field>`, `profile-confirm`, `profile-edit`, `profile-edit-form`, `profile-input-<field>`, `profile-input-channel-<channel>`, `profile-save`, `profile-cancel`, `profile-error` |
| Claim | `claim-step`, `claim-form`, `claim-email`, `claim-submit`, `claim-status` (`data-claim-status`=none/link_sent/claimed), `claim-error` |
| Checks | `checks-step`, `checks-heading`, `checks-list`, `check-<name>` (`data-status`), `check-status-<name>`, `check-action-<name>` |
| Decision | `decision` (`data-tier`), `decision-message`, `decision-limit`, `decision-conditions` |
| Payment | `payment-step`, `integration-primary` (`data-integration-id`), `integration-alternatives`, `send-test-payment` (link, opens a new tab), `payment-waiting`, `payment-preparing`, `payment-received` |
| Live | `live-banner`, `ttft` (`data-ttft-seconds`) |
| Other states | `status-in_review`, `status-declined`, `status-waitlisted`, `resume-loading`, `resume-missing`, `start-over`, `resume-error`, `resume-retry` |

## Design notes
- **SSE:** `src/lib/sse.ts` is a fetch-based EventSource replacement, because the API needs `Authorization` and refuses
  tokens in query strings. It does WHATWG parsing, `Last-Event-ID` resume, `retry:`, backoff with jitter, `Retry-After`,
  and stops on 401/404/204. Each page load replays from the start of the case to rebuild the transcript, and the reducer
  (`src/lib/caseReducer.ts`) is idempotent per event id and monotonic, so replay over a newer snapshot never regresses.
- **Privacy:** the email in the claim step is read from an uncontrolled input at submit time and cleared afterwards. It
  never enters React state, the reducer, logs or analytics. `no-console` and `react/no-danger` are lint errors. All API
  text renders as text nodes, and vendor URLs go through `safeExternalUrl` (http/https only).
- **CSP:** per-request nonce plus `'strict-dynamic'` from `src/middleware.ts`, with no `unsafe-inline` or
  `unsafe-eval` in production.
- **i18n:** every string is in `src/i18n/messages.ts`. The notice copy is a placeholder pending legal review.
