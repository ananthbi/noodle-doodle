import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { OnboardingApp } from "@/components/OnboardingApp";
import { PrivacyNotice } from "@/components/PrivacyNotice";
import { t } from "@/i18n/messages";
import { getApiBaseUrl } from "@/lib/config";
import { isCaseId } from "@/lib/session";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
};

export default async function ResumePage({ params }: { params: Promise<{ caseId: string }> }) {
  const { caseId } = await params;
  if (!isCaseId(caseId)) notFound();
  return (
    <>
      <h1 className="text-2xl font-semibold text-stone-900">{t("app.tagline")}</h1>
      <PrivacyNotice compact />
      <OnboardingApp apiBaseUrl={getApiBaseUrl()} initialCaseId={caseId} />
    </>
  );
}
