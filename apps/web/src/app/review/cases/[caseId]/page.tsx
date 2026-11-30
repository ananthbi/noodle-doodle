import { notFound } from "next/navigation";
import { ReviewApp } from "@/components/review/ReviewApp";
import { getApiBaseUrl } from "@/lib/config";
import { isDevStaffLoginEnabled } from "@/lib/devStaffLogin";
import { isCaseId } from "@/lib/session";

export default async function ReviewCasePage({ params }: { params: Promise<{ caseId: string }> }) {
  const { caseId } = await params;
  if (!isCaseId(caseId)) notFound();
  return (
    <ReviewApp
      apiBaseUrl={getApiBaseUrl()}
      devLogin={isDevStaffLoginEnabled()}
      view={{ kind: "case", caseId }}
    />
  );
}
