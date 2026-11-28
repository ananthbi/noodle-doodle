import { t } from "@/i18n/messages";

/**
 * Notice at collection, including the automated-decision notice. Rendered on the server, above the first input,
 * so it is visible before the merchant types anything. Copy is a placeholder pending legal review.
 */
export function PrivacyNotice({ compact = false }: { compact?: boolean }) {
  return (
    <section
      aria-labelledby="privacy-heading"
      data-testid="privacy-notice"
      className="rounded-xl border border-emerald-800/30 bg-emerald-50 p-5 text-stone-900"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="privacy-heading" className="text-base font-semibold">
          {t("privacy.heading")}
        </h2>
        <span
          data-testid="privacy-notice-draft"
          className="rounded-full border border-amber-800/40 bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-900"
        >
          {t("privacy.draftBadge")}
        </span>
      </div>
      {compact ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-sm font-medium text-emerald-900 underline">
            {t("privacy.showFull")}
          </summary>
          <NoticeBody />
        </details>
      ) : (
        <NoticeBody />
      )}
    </section>
  );
}

function NoticeBody() {
  return (
    <ul className="mt-3 list-disc space-y-2 pl-5 text-sm leading-relaxed">
      <li>{t("privacy.collect")}</li>
      <li>{t("privacy.sensitive")}</li>
      <li data-testid="privacy-notice-automated">{t("privacy.automated")}</li>
      <li>{t("privacy.ai")}</li>
      <li>{t("privacy.rights")}</li>
    </ul>
  );
}
