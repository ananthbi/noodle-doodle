import { ReviewApp } from "@/components/review/ReviewApp";
import { getApiBaseUrl } from "@/lib/config";
import { isDevStaffLoginEnabled } from "@/lib/devStaffLogin";
import { filtersFromSearch } from "@/lib/review";

type SearchParams = Promise<Record<string, string | string[] | undefined>>;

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
