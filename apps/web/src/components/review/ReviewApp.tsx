"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createReviewClient } from "@/api/client";
import { tr } from "@/i18n/reviewMessages";
import type { QueueFilters } from "@/lib/review";
import {
  clearStaffSession,
  isReviewer,
  loadStaffSession,
  saveStaffToken,
  type StaffSession,
} from "@/lib/staffSession";
import { secondaryButton } from "../ui";
import { ReviewCaseDetail } from "./ReviewCaseDetail";
import { ReviewContext, type ReviewContextValue } from "./ReviewContext";
import { ReviewQueue } from "./ReviewQueue";
import { StaffSignIn } from "./StaffSignIn";

export type ReviewView = { kind: "queue"; filters: QueueFilters } | { kind: "case"; caseId: string };

interface Props {
  apiBaseUrl: string;
  devLogin: boolean;
  view: ReviewView;
}

type AuthState = { phase: "checking" } | { phase: "signedOut"; expired: boolean } | { phase: "signedIn"; session: StaffSession };

/** Reviewer console shell: staff sign-in, who-am-I bar, console-wide live region, then the queue or a case. */
export function ReviewApp({ apiBaseUrl, devLogin, view }: Props) {
  const [auth, setAuth] = useState<AuthState>({ phase: "checking" });
  const [announcement, setAnnouncement] = useState("");
  const tokenRef = useRef<string | null>(null);

  // The token lives in sessionStorage, which only exists in the browser: read it after hydration.
  useEffect(() => {
    const session = loadStaffSession();
    tokenRef.current = session?.token ?? null;
    setAuth(session ? { phase: "signedIn", session } : { phase: "signedOut", expired: false });
  }, []);

  const signOut = useCallback((expired = false) => {
    clearStaffSession();
    tokenRef.current = null;
    setAuth({ phase: "signedOut", expired });
  }, []);

  // Sign out when the (short-lived) token expires rather than failing the next request.
  const expiresAt = auth.phase === "signedIn" ? auth.session.expiresAt : null;
  useEffect(() => {
    if (expiresAt === null) return;
    const timer = setTimeout(() => signOut(true), Math.max(0, expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [expiresAt, signOut]);

  const handleToken = useCallback((token: string): boolean => {
    const session = saveStaffToken(token);
    if (!session) return false;
    tokenRef.current = session.token;
    setAuth({ phase: "signedIn", session });
    setAnnouncement(tr("review.signIn.signedInAs", { subject: session.subject }));
    return true;
  }, []);

  const client = useMemo(() => createReviewClient(apiBaseUrl, () => tokenRef.current), [apiBaseUrl]);

  const context = useMemo<ReviewContextValue | null>(
    () =>
      auth.phase === "signedIn"
        ? { client, session: auth.session, announce: setAnnouncement, signOut }
        : null,
    [auth, client, signOut],
  );

  return (
    <div className="space-y-6" data-testid="review-console" data-auth={auth.phase}>
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only" data-testid="review-announcer">
        {announcement}
      </div>

      {auth.phase === "checking" ? (
        <p role="status" className="text-stone-800" data-testid="review-loading">
          {tr("review.loading")}
        </p>
      ) : null}

      {auth.phase === "signedOut" ? (
        <StaffSignIn apiBaseUrl={apiBaseUrl} devLogin={devLogin} expired={auth.expired} onToken={handleToken} />
      ) : null}

      {context ? (
        <>
          <div
            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-stone-300 bg-white px-4 py-3"
            data-testid="staff-identity"
            data-subject={context.session.subject}
            data-roles={context.session.roles.join(" ")}
          >
            <p className="text-sm text-stone-900">
              {tr("review.signIn.signedInAs", { subject: context.session.subject })}{" "}
              <span className="text-stone-700">
                (
                {context.session.roles.includes("senior_analyst")
                  ? tr("review.role.senior_analyst")
                  : context.session.roles.includes("analyst")
                    ? tr("review.role.analyst")
                    : tr("review.role.none")}
                )
              </span>
            </p>
            <button type="button" className={secondaryButton} onClick={() => signOut(false)} data-testid="staff-signout">
              {tr("review.signIn.signOut")}
            </button>
          </div>
          {isReviewer(context.session) ? (
            <ReviewContext.Provider value={context}>
              {view.kind === "queue" ? (
                <ReviewQueue initialFilters={view.filters} />
              ) : (
                <ReviewCaseDetail caseId={view.caseId} />
              )}
            </ReviewContext.Provider>
          ) : (
            <p role="alert" className="text-stone-900" data-testid="staff-no-role">
              {tr("review.signIn.noRole")}
            </p>
          )}
        </>
      ) : null}
    </div>
  );
}
