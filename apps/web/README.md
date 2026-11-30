# apps/web: OnboardKit merchant app and reviewer console (F-1, J1-J5, J9)

Next.js 15 App Router, TypeScript strict, Tailwind v4. Package manager: `npx --yes pnpm@9.15.0`.

| Script | What it does |
|---|---|
| `pnpm gen:api` | Regenerates `src/api/schema.d.ts` from `packages/contracts/openapi.yaml` (openapi-typescript) |
| `pnpm check:api` | Fails if the generated types are stale (CI drift gate) |
| `pnpm lint` / `pnpm typecheck` | ESLint (zero warnings) / `tsc --noEmit` |
| `pnpm test` | Vitest unit tests (SSE client, case reducer, API clients, helpers) and component tests (`*.test.tsx`, rendered to static markup with `react-dom/server`) |
| `pnpm build` / `pnpm start` | Production build (`output: "standalone"`) / server on port 3000 |
| `pnpm e2e` | Playwright web-only journeys with a stubbed API (run `pnpm exec playwright install chromium` once, after `pnpm build`) |

**Env** (all read on the server at request time, never inlined at build, so one image serves every environment):
- `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`): API origin; also sets the CSP `connect-src`.
- `ENV`: only `local` or `test` enables the **dev-only staff sign-in** on `/review` (see below). Unset or any other
  value shows the SSO notice instead. Never set it to local/test in sandbox or prod. Playwright sets `ENV=test`.

Health: `GET /healthz`.

## Routes
- `/`: notice at collection (incl. automated-decision notice) → start form → chat, draft, claim, checks, decision,
  payment, live. Also the M2 states: in review, T2 conditions (J4), decline + appeal (J9), waitlist (J5).
- `/c/{caseId}`: resume. Works in the tab that holds the session (token in `sessionStorage`); otherwise shows the
  `resume-missing` state until the magic-link verify flow exists.
- `/review`: reviewer console queue (staff only, `noindex`). Filters and the page cursor live in the URL.
- `/review/cases/{caseId}`: evidence pack, assignment and decision/appeal forms.

## Staff sign-in (ADR-0010)
Production analysts sign in through the tenant's OIDC IdP. That browser redirect flow is not built yet (blocked on the
IdP/org mapping work), so outside local/test `/review` shows `sso-unavailable`. In local/test, `dev-signin-form` mints
a 15-minute token from the API's `POST /dev-oidc/token` (mounted by the API only when its own `ENV` is local|test),
scoped to `ten_default` through the dev `tenant_id` (`tid`) claim, which the API trusts only in local/test; real staff
tokens get their tenant from the IdP `org_id` via the API's `STAFF_ORG_TENANTS`. The
staff token lives in `sessionStorage` only; its claims are decoded for display, and the API enforces every role.

## data-testid contract (stable; QA's tests/e2e depends on it)
### Merchant app
| Step | Test ids |
|---|---|
| Notice | `privacy-notice`, `privacy-notice-automated`, `privacy-notice-draft` |
| Start | `start-step`, `start-form`, `start-description`, `start-url`, `start-submit`, `start-description-error`, `start-url-error`, `start-error` |
| Shell | `onboarding` (`data-phase`, `data-case-status`), `announcer`, `connection-status` (`data-state`) |
| Chat | `chat-panel`, `chat-log`, `chat-message` (`data-role`=agent/merchant, `data-delivery`), `chat-retry`, `chat-thinking`, `chat-form`, `chat-input`, `chat-send` |
| Draft profile | `profile-card` (`data-confirmed`), `profile-field-<field>`, `profile-confirm`, `profile-edit`, `profile-edit-form`, `profile-input-<field>`, `profile-input-channel-<channel>`, `profile-save`, `profile-cancel`, `profile-error` |
| Claim | `claim-step`, `claim-form`, `claim-email`, `claim-submit`, `claim-status` (`data-claim-status`=none/link_sent/claimed), `claim-error` |
| Checks | `checks-step`, `checks-heading`, `checks-list`, `check-<name>` (`data-status`), `check-status-<name>`, `check-action-<name>` |
| Decision (J4) | `decision` (`data-tier`), `decision-message`, `decision-limit`, `decision-conditions`, `decision-conditions-intro`, `decision-condition` (`data-code`), `decision-condition-help` |
| Appeal (J9) | `appeal-panel` (`data-appeal-status`=open/decided, `data-outcome`), `appeal-message` (`data-template-id`), `appeal-due`, `appeal-statements` (`data-submitted`, `data-max`), `appeal-status`, `appeal-claim-prompt`, `appeal-claim-button`, `appeal-form`, `appeal-statement`, `appeal-submit`, `appeal-error` (`data-error`=empty/claim_required/closed/limit/unavailable/invalid/error), `appeal-limit-reached`, `appeal-outcome` (`data-outcome`) |
| Payment | `payment-step`, `integration-primary` (`data-integration-id`), `integration-alternatives`, `send-test-payment` (link, opens a new tab), `payment-waiting`, `payment-preparing`, `payment-received` |
| Live | `live-banner`, `ttft` (`data-ttft-seconds`) |
| Other states (J5) | `status-<status>`, `status-<status>-message`, `status-<status>-next` for `in_review`/`declined`/`waitlisted`; `resume-loading`, `resume-missing`, `start-over`, `resume-error`, `resume-retry` |

### Reviewer console (`/review`)
| Area | Test ids |
|---|---|
| Shell | `review-console` (`data-auth`=checking/signedOut/signedIn), `review-announcer` (polite live region), `review-loading` |
| Sign-in | `staff-signin`, `sso-unavailable`, `staff-session-expired`, `dev-signin-form`, `dev-signin-warning`, `dev-signin-subject`, `dev-signin-role-analyst`, `dev-signin-role-senior_analyst`, `dev-signin-submit`, `dev-signin-error`, `staff-identity` (`data-subject`, `data-roles`), `staff-signout`, `staff-no-role` |
| Queue filters | `queue-filters`, `filter-kind`, `filter-industry`, `filter-country`, `filter-sla`, `filter-assignee`, `filter-assignee-subject` (senior only), `filter-min-age`, `filter-max-age`, `filter-sort`, `filter-apply`, `filter-reset` |
| Queue | `review-queue`, `queue-loading`, `queue-error`, `queue-retry`, `queue-empty`, `queue-table`, `queue-row` (`data-case-id`, `data-review-item-id`, `data-kind`, `data-sla-state`, `data-assigned-to-me`), `queue-row-link`, `queue-row-sla`, `queue-row-age` (`data-age-seconds`), `queue-row-assignee`, `queue-row-injection`, `queue-pagination`, `queue-first`, `queue-prev`, `queue-next` |
| Case | `review-case` (`data-case-id`), `review-back`, `review-case-loading`, `review-case-error`, `review-case-retry`, `review-case-header` (`data-kind`, `data-open`), `review-case-title` (focused on load), `review-case-id`, `review-case-status`, `review-case-sla` (`data-sla-state`), `review-case-closed`, `decision-result` (focused after a decision) |
| Assignment | `assignment` (`data-assignee`, `data-assigned-to-me`), `assignment-status`, `assign-me`, `unassign`, `take-over` (senior), `assignment-problem`, `assignment-reload` |
| Evidence | `evidence-profile`, `evidence-profile-business_name`, `evidence-profile-industry`, `evidence-profile-web_url`, `evidence-profile-description` (fenced), `evidence-signals`, `evidence-signal` (`data-signal-code`, `data-source-kind`), `evidence-signal-url`, `evidence-signal-excerpt` (fenced), `signal-injection-note`, `evidence-checks`, `evidence-check-<check>` (`data-status`), `evidence-check-vendor-ref`, `evidence-check-category-match`, `evidence-risk`, `evidence-risk-score`, `evidence-risk-tier`, `evidence-risk-item`, `evidence-policy`, `evidence-policy-version`, `evidence-decisions`, `evidence-decision` (`data-tier`, `data-decided-by-kind`), `evidence-appeal`, `evidence-appeal-status`, `evidence-appeal-no-statements`, `appeal-statement`, `appeal-statement-text` (fenced), `evidence-audit`, `evidence-audit-toggle`, `evidence-audit-entry` |
| Untrusted fence | every fenced block has `data-trust="untrusted"` plus `<id>-source` (source label/URL as text) and `<id>-body` (the inert text) |
| Advisory summary | `advisory-summary` (`data-generator`), `advisory-label`, `advisory-claim`, `advisory-citation` (`data-ref`, `data-resolved`=true/false) |
| Decision panel | `decision-panel`, `decision-unavailable-closed`, `decision-unavailable-policy`, `decision-unavailable-role`, `decision-unavailable-assign` |
| Decision form | `decision-form` (`data-mode`=review/appeal, `data-step`=edit/confirm), `decision-edit`, `decision-outcome-approve`/`-decline`/`-overturn`/`-uphold`, `decision-reason`, `decision-limit-input`, `decision-limit-hint`, `decision-condition-mandatory-<code>`, `decision-condition-<code>` (checkbox), `decision-four-eyes-note`, `decision-note`, `decision-agreement-agree`/`-disagree`/`-not_used`, `decision-error-summary`, `decision-review`, `decision-confirm-step`, `decision-confirm-outcome`, `decision-confirm-limit`, `decision-confirm`, `decision-back`, `decision-problem` (`data-problem-code`, e.g. `decision_outside_policy`, `four_eyes_conflict`), `decision-problem-errors`, `decision-reload` |
| Four-eyes (P1) | `proposal-review` (`data-proposal-id`), `proposal-senior-only`, `proposal-own`, `proposal-note`, `proposal-confirm`, `proposal-reject`, `proposal-problem` |

## Design notes
- **SSE:** `src/lib/sse.ts` is a fetch-based EventSource replacement, because the API needs `Authorization` and refuses
  tokens in query strings. It does WHATWG parsing, `Last-Event-ID` resume, `retry:`, backoff with jitter, `Retry-After`,
  and stops on 401/404/204. Each page load replays from the start of the case to rebuild the transcript, and the reducer
  (`src/lib/caseReducer.ts`) is idempotent per event id and monotonic, so replay over a newer snapshot never regresses.
  The only way back from `declined` is an overturned appeal.
- **Privacy:** the email in the claim step and the appeal statement are read from uncontrolled inputs at submit time and
  cleared after acceptance. They never enter React state, the reducer, logs or analytics. `no-console` and
  `react/no-danger` are lint errors. All API text renders as text nodes, and vendor URLs go through `safeExternalUrl`
  (http/https only).
- **Untrusted text in the console:** website excerpts, the merchant description and appeal statements render in a
  labelled, dashed fence (`components/review/UntrustedText.tsx`) as one text node in `<pre>`. Nothing is auto-linked
  (source URLs are plain text), and bidi or zero-width characters are shown as `[U+XXXX]`. An injection signal comes
  with a note that it is never a reason to decline on its own (ADR-0001).
- **Advisory summary:** labelled "Advisory", placed beside the decision form and never pre-filling it. Each citation links
  to the evidence item's anchor, and unresolvable citations are marked.
- **Decisions:** bounds come from the pinned `approval_options`. The form validates them, a confirm step precedes
  submit (WCAG 3.3.4), and the same Idempotency-Key is reused only for an identical body. API problems show plain
  copy, the stable `code`, field errors and the trace id.
- **CSP:** per-request nonce plus `'strict-dynamic'` from `src/middleware.ts`, with no `unsafe-inline` or
  `unsafe-eval` in production.
- **i18n:** merchant strings are in `src/i18n/messages.ts` and reviewer strings in `src/i18n/reviewMessages.ts`
  (kept apart so no staff copy ships on the merchant path). The notice copy is a placeholder pending legal review.
