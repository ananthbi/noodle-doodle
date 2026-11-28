import type { Metadata, Viewport } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import { t } from "@/i18n/messages";
import "./globals.css";

export const metadata: Metadata = {
  title: t("app.title"),
  description: t("app.tagline"),
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // Reading request headers opts every page into dynamic rendering, which the per-request CSP nonce requires.
  await headers();
  return (
    <html lang="en-US">
      <body className="min-h-screen font-sans antialiased">
        <a
          href="#main"
          className="sr-only rounded bg-white px-3 py-2 font-medium text-emerald-900 focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:outline focus:outline-2 focus:outline-emerald-900"
        >
          {t("app.skipToContent")}
        </a>
        <header className="border-b border-stone-300 bg-white">
          <div className="mx-auto max-w-6xl px-4 py-4 sm:px-6">
            <p className="text-lg font-semibold text-stone-900">{t("app.title")}</p>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="mx-auto max-w-6xl space-y-6 px-4 py-6 focus:outline-none sm:px-6">
          {children}
        </main>
      </body>
    </html>
  );
}
