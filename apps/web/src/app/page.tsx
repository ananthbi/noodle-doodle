import { OnboardingApp } from "@/components/OnboardingApp";
import { PrivacyNotice } from "@/components/PrivacyNotice";
import { t } from "@/i18n/messages";
import { getApiBaseUrl } from "@/lib/config";

export default function HomePage() {
  return (
    <>
      <h1 className="text-2xl font-semibold text-stone-900">{t("app.tagline")}</h1>
      {/* The notice at collection renders before the first input (server-rendered, no JS needed to see it). */}
      <PrivacyNotice />
      <OnboardingApp apiBaseUrl={getApiBaseUrl()} initialCaseId={null} />
    </>
  );
}
