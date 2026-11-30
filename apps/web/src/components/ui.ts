/** Shared Tailwind class strings. Colours are chosen for WCAG 2.2 AA contrast (>= 4.5:1 for text). */
export const focusRing =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-900";

export const card = "rounded-xl border border-stone-300 bg-white p-5 shadow-sm";

export const heading = "text-lg font-semibold text-stone-900 focus:outline-none";

export const primaryButton = `inline-flex min-h-11 items-center justify-center rounded-lg bg-emerald-800 px-4 py-2 font-semibold text-white hover:bg-emerald-900 disabled:cursor-not-allowed disabled:bg-stone-500 ${focusRing}`;

export const secondaryButton = `inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-400 bg-white px-4 py-2 font-medium text-stone-900 hover:bg-stone-100 disabled:cursor-not-allowed disabled:text-stone-500 ${focusRing}`;

export const input = `block w-full rounded-lg border border-stone-500 bg-white px-3 py-2 text-stone-900 placeholder:text-stone-500 aria-[invalid=true]:border-red-700 ${focusRing}`;

export const label = "block font-medium text-stone-900";

export const hint = "mt-1 text-sm text-stone-700";

export const errorText = "mt-1 text-sm font-medium text-red-800";

export const linkText = `font-medium text-emerald-900 underline underline-offset-2 hover:text-emerald-950 ${focusRing}`;

export const tableCell = "border-b border-stone-200 px-3 py-2 text-left align-top text-sm text-stone-900";

export const tableHead = "border-b-2 border-stone-400 px-3 py-2 text-left text-sm font-semibold text-stone-900";

export const badge = "inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-semibold";

/** Badge colours; every pair is >= 4.5:1 text contrast. Never rely on colour alone: badges always carry text. */
export const badgeTone = {
  neutral: "border-stone-500 bg-stone-100 text-stone-900",
  ok: "border-emerald-700 bg-emerald-50 text-emerald-950",
  warn: "border-amber-700 bg-amber-50 text-amber-950",
  danger: "border-red-700 bg-red-50 text-red-900",
  info: "border-sky-700 bg-sky-50 text-sky-950",
} as const;

export const dangerButton = `inline-flex min-h-11 items-center justify-center rounded-lg bg-red-800 px-4 py-2 font-semibold text-white hover:bg-red-900 disabled:cursor-not-allowed disabled:bg-stone-500 ${focusRing}`;
