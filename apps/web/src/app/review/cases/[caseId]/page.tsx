import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { ReviewApp } from "@/components/review/ReviewApp";
import { t } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";
import { getApiBaseUrl } from "@/lib/config";
import { isDevStaffLoginEnabled } from "@/lib/devStaffLogin";
import { isCaseId } from "@/lib/session";

export const metadata: Metadata = {
  title: `${tr("review.case.titleReview")} · ${tr("review.title")} · ${t("app.title")}`,
  robots: { index: false, follow: false },
};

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
