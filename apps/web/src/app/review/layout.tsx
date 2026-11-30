import type { Metadata } from "next";
import type { ReactNode } from "react";
import { t } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";

export const metadata: Metadata = {
  title: `${tr("review.title")} · ${t("app.title")}`,
  robots: { index: false, follow: false },
};

/** Staff-only area (ADR-0010). No merchant privacy notice here; analysts see masked evidence only. */
export default function ReviewLayout({ children }: { children: ReactNode }) {
  return (
    <>
      <h1 className="text-2xl font-semibold text-stone-900">{tr("review.title")}</h1>
      {children}
    </>
  );
}
