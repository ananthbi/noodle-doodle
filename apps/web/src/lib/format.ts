import type { Money } from "@/api/types";
import { DEFAULT_LOCALE, t } from "@/i18n/messages";

/** Format integer minor units with the currency's own fraction digits (ISO 4217 via Intl). */
export function formatMoney(money: Money, locale: string = DEFAULT_LOCALE): string {
  const formatter = new Intl.NumberFormat(locale, { style: "currency", currency: money.currency });
  const digits = formatter.resolvedOptions().maximumFractionDigits ?? 2;
  return formatter.format(money.amount_minor / 10 ** digits);
}

/** Convert a whole-unit amount the merchant typed into minor units. */
export function toMinorUnits(major: number, currency: string, locale: string = DEFAULT_LOCALE): number {
  const digits =
    new Intl.NumberFormat(locale, { style: "currency", currency }).resolvedOptions()
      .maximumFractionDigits ?? 2;
  return Math.round(major * 10 ** digits);
}

export function fromMinorUnits(money: Money, locale: string = DEFAULT_LOCALE): number {
  const digits =
    new Intl.NumberFormat(locale, { style: "currency", currency: money.currency }).resolvedOptions()
      .maximumFractionDigits ?? 2;
  return money.amount_minor / 10 ** digits;
}

/** A calendar date for merchant copy ("December 7, 2026"). Empty for an unparseable timestamp. */
export function formatDate(iso: string, locale: string = DEFAULT_LOCALE): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return "";
  return new Intl.DateTimeFormat(locale, { dateStyle: "long" }).format(ms);
}

export function formatDuration(totalSeconds: number): string {
  const rounded = Math.max(0, Math.round(totalSeconds));
  const minutes = Math.floor(rounded / 60);
  const seconds = rounded % 60;
  if (minutes === 0) return t("duration.seconds", { seconds });
  return t("duration.minutesSeconds", { minutes, seconds });
}
