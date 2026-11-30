import type { Metadata } from "next";
import { ReviewApp } from "@/components/review/ReviewApp";
import { t } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";
import { getApiBaseUrl } from "@/lib/config";
import { isDevStaffLoginEnabled } from "@/lib/devStaffLogin";
import { filtersFromSearch } from "@/lib/review";

export const metadata: Metadata = {
  title: `${tr("review.queue.heading")} · ${tr("review.title")} · ${t("app.title")}`,
  robots: { index: false, follow: false },
};

type SearchParams =Promise<Record<string, string | string[] | undefined>>;

export default async function ReviewQueuePage({ searchParams }: { searchParams: SearchParams }) {
  const raw = await searchParams;
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value === "string") search.set(key, value);
  }
  return (
    <ReviewApp
      apiBaseUrl={getApiBaseUrl()}
      devLogin={isDevStaffLoginEnabled()}
      view={{ kind: "queue", filters: filtersFromSearch(search) }}
    />
  );
}
