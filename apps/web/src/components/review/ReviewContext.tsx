"use client";

import { createContext, useContext } from "react";
import type { ReviewClient } from "@/api/client";
import type { StaffSession } from "@/lib/staffSession";

export interface ReviewContextValue {
  readonly client: ReviewClient;
  readonly session: StaffSession;
  /** Polite screen-reader announcement (console-wide live region). */
  announce(message: string): void;
  /** Drop the staff token; `expired` shows the "session ended" notice on the sign-in screen. */
  signOut(expired?: boolean): void;
}

export const ReviewContext = createContext<ReviewContextValue | null>(null);

export function useReview(): ReviewContextValue {
  const value = useContext(ReviewContext);
  if (!value) throw new Error("useReview must be used inside <ReviewApp>");
  return value;
}
