"use client";

import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import type { Channel, MerchantProfileView, ProfileEdits, Segment } from "@/api/types";
import { en, t, type MessageKey } from "@/i18n/messages";
import { formatMoney, fromMinorUnits, toMinorUnits } from "@/lib/format";
import type { ConfirmResult } from "./useOnboarding";
import { card, errorText, heading, hint, input, label, primaryButton, secondaryButton } from "./ui";

const SEGMENTS: readonly Segment[] = ["sole_prop", "smb", "enterprise"];
const CHANNELS: readonly Channel[] = ["social", "in_person", "website", "invoice", "platform", "api"];
const COUNTRIES = ["US", "CA"] as const;
const INDUSTRIES = [
  "retail_goods",
  "food_beverage",
  "digital_creator",
  "professional_services",
  "saas_software",
  "travel_ticketing",
  "cbd_nutraceutical",
  "_unknown",
] as const;

/** Label for a pack id; unknown ids fall back to the raw id (shown as text, never HTML). */
function labelFor(prefix: string, id: string | null | undefined): string {
  if (!id) return t("profile.notSet");
  const key = `${prefix}.${id}`;
  return key in en ? en[key as MessageKey] : id;
}

function defaultCurrency(profile: MerchantProfileView): string {
  return profile.expected_monthly_volume?.currency ?? (profile.country === "CA" ? "CAD" : "USD");
}

interface Props {
  profile: MerchantProfileView;
  confirmed: boolean;
  canConfirm: boolean;
  onConfirm: (edits?: ProfileEdits) => Promise<ConfirmResult>;
}

export function ProfileCard({ profile, confirmed, canConfirm, onConfirm }: Props) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const firstFieldRef = useRef<HTMLInputElement>(null);
  const restoreFocus = useRef(false);

  useEffect(() => {
    if (editing) firstFieldRef.current?.focus();
    else if (restoreFocus.current) {
      restoreFocus.current = false;
      editButtonRef.current?.focus();
    }
  }, [editing]);

  async function submit(edits?: ProfileEdits) {
    if (!profile.country && !edits?.country) {
      // Nothing can be decided without a country: ask for it instead of confirming.
      setError(t("profile.countryRequired"));
      setEditing(true);
      return;
    }
    setBusy(true);
    setError(null);
    const result = await onConfirm(edits);
    setBusy(false);
    if (result === "ok") setEditing(false);
    else
      setError(
        result === "conflict"
          ? t("profile.conflict")
          : result === "invalid"
            ? t("profile.countryRequired")
            : t("profile.error"),
      );
  }

  const rows: { field: string; label: string; value: string }[] = [
    { field: "business_name", label: t("profile.businessName"), value: profile.business_name ?? t("profile.notSet") },
    { field: "description", label: t("profile.description"), value: profile.description ?? t("profile.notSet") },
    { field: "industry_id", label: t("profile.industry"), value: labelFor("industry", profile.industry_id) },
    { field: "segment", label: t("profile.segment"), value: labelFor("segment", profile.segment) },
    { field: "country", label: t("profile.country"), value: labelFor("country", profile.country) },
    {
      field: "channels",
      label: t("profile.channels"),
      value:
        profile.channels.length > 0
          ? profile.channels.map((c) => labelFor("channel", c)).join(", ")
          : t("profile.notSet"),
    },
    { field: "web_url", label: t("profile.webUrl"), value: profile.web_url ?? t("profile.notSet") },
    {
      field: "expected_monthly_volume",
      label: t("profile.volume"),
      value: profile.expected_monthly_volume ? formatMoney(profile.expected_monthly_volume) : t("profile.notSet"),
    },
  ];

  return (
    <section
      aria-labelledby="profile-heading"
      className={card}
      data-testid="profile-card"
      data-confirmed={confirmed ? "true" : "false"}
    >
      <h2 id="profile-heading" tabIndex={-1} className={heading}>
        {confirmed ? t("profile.confirmedHeading") : t("profile.heading")}
      </h2>
      {!confirmed ? <p className="mt-1 text-sm text-stone-700">{t("profile.intro")}</p> : null}

      {editing ? (
        <EditForm
          profile={profile}
          busy={busy}
          firstFieldRef={firstFieldRef}
          onCancel={() => {
            restoreFocus.current = true;
            setEditing(false);
            setError(null);
          }}
          onSubmit={(edits) => void submit(edits)}
        />
      ) : (
        <dl className="mt-4 grid grid-cols-1 gap-x-4 gap-y-2 sm:grid-cols-[minmax(0,10rem)_1fr]">
          {rows.map((row) => (
            <div key={row.field} className="contents" data-testid={`profile-field-${row.field}`}>
              <dt className="text-sm text-stone-700">{row.label}</dt>
              <dd className="break-words text-stone-900">{row.value}</dd>
            </div>
          ))}
        </dl>
      )}

      {error ? (
        <p role="alert" className={errorText} data-testid="profile-error">
          {error}
        </p>
      ) : null}

      {canConfirm && !confirmed && !editing ? (
        <div className="mt-5 flex flex-wrap gap-3">
          <button
            type="button"
            className={primaryButton}
            disabled={busy}
            onClick={() => void submit()}
            data-testid="profile-confirm"
          >
            {busy ? t("profile.confirming") : t("profile.confirm")}
          </button>
          <button
            type="button"
            ref={editButtonRef}
            className={secondaryButton}
            disabled={busy}
            onClick={() => setEditing(true)}
            data-testid="profile-edit"
          >
            {t("profile.edit")}
          </button>
        </div>
      ) : null}
    </section>
  );
}

interface EditFormProps {
  profile: MerchantProfileView;
  busy: boolean;
  firstFieldRef: RefObject<HTMLInputElement | null>;
  onCancel: () => void;
  onSubmit: (edits: ProfileEdits) => void;
}

function EditForm({ profile, busy, firstFieldRef, onCancel, onSubmit }: EditFormProps) {
  const currency = defaultCurrency(profile);
  const industryOptions: readonly string[] =
    profile.industry_id && !(INDUSTRIES as readonly string[]).includes(profile.industry_id)
      ? [profile.industry_id, ...INDUSTRIES]
      : INDUSTRIES;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const edits: ProfileEdits = {};
    const text = (name: string): string => String(form.get(name) ?? "").trim();

    const businessName = text("business_name");
    if (businessName !== "" && businessName !== (profile.business_name ?? "")) edits.business_name = businessName;
    const description = text("description");
    if (description !== (profile.description ?? "")) edits.description = description;
    const industry = text("industry_id");
    if (industry !== "" && industry !== profile.industry_id) edits.industry_id = industry;
    const segment = text("segment") as Segment | "";
    if (segment !== "" && segment !== profile.segment) edits.segment = segment;
    const country = text("country");
    if (country !== "" && country !== profile.country) edits.country = country;
    const channels = form.getAll("channels").map(String) as Channel[];
    const sameChannels =
      channels.length === profile.channels.length && channels.every((c) => profile.channels.includes(c));
    if (!sameChannels) edits.channels = channels;
    const webUrl = text("web_url");
    if (webUrl !== "" && webUrl !== (profile.web_url ?? "")) {
      edits.web_url = /^https?:\/\//i.test(webUrl) ? webUrl : `https://${webUrl}`;
    }
    const volume = text("volume");
    if (volume !== "") {
      const major = Number(volume);
      const nextCurrency = country === "CA" ? "CAD" : country === "US" ? "USD" : currency;
      if (Number.isFinite(major) && major >= 0) {
        const amountMinor = toMinorUnits(major, nextCurrency);
        const existing = profile.expected_monthly_volume;
        if (!existing || existing.amount_minor !== amountMinor || existing.currency !== nextCurrency) {
          edits.expected_monthly_volume = { amount_minor: amountMinor, currency: nextCurrency };
        }
      }
    }
    onSubmit(edits);
  }

  return (
    <form onSubmit={handleSubmit} className="mt-4 space-y-4" data-testid="profile-edit-form" aria-label={t("profile.editHeading")}>
      <div>
        <label htmlFor="edit-business-name" className={label}>
          {t("profile.businessName")}
        </label>
        <input
          id="edit-business-name"
          ref={firstFieldRef}
          name="business_name"
          type="text"
          maxLength={200}
          autoComplete="organization"
          defaultValue={profile.business_name ?? ""}
          className={`${input} mt-1`}
          data-testid="profile-input-business_name"
        />
      </div>
      <div>
        <label htmlFor="edit-description" className={label}>
          {t("profile.description")}
        </label>
        <textarea
          id="edit-description"
          name="description"
          rows={3}
          maxLength={2000}
          defaultValue={profile.description ?? ""}
          className={`${input} mt-1`}
          data-testid="profile-input-description"
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="edit-industry" className={label}>
            {t("profile.industry")}
          </label>
          <select
            id="edit-industry"
            name="industry_id"
            defaultValue={profile.industry_id ?? ""}
            className={`${input} mt-1`}
            data-testid="profile-input-industry_id"
          >
            {profile.industry_id ? null : <option value="">{t("profile.notSet")}</option>}
            {industryOptions.map((id) => (
              <option key={id} value={id}>
                {labelFor("industry", id)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="edit-segment" className={label}>
            {t("profile.segment")}
          </label>
          <select
            id="edit-segment"
            name="segment"
            defaultValue={profile.segment ?? ""}
            className={`${input} mt-1`}
            data-testid="profile-input-segment"
          >
            {profile.segment ? null : <option value="">{t("profile.notSet")}</option>}
            {SEGMENTS.map((id) => (
              <option key={id} value={id}>
                {labelFor("segment", id)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="edit-country" className={label}>
            {t("profile.country")}
          </label>
          <select
            id="edit-country"
            name="country"
            defaultValue={profile.country ?? ""}
            required
            className={`${input} mt-1`}
            data-testid="profile-input-country"
          >
            {profile.country ? null : <option value="">{t("profile.notSet")}</option>}
            {COUNTRIES.map((id) => (
              <option key={id} value={id}>
                {labelFor("country", id)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="edit-volume" className={label}>
            {t("profile.volume")}
          </label>
          <p id="edit-volume-hint" className={hint}>
            {t("profile.volumeHint", { currency })}
          </p>
          <input
            id="edit-volume"
            name="volume"
            type="number"
            inputMode="numeric"
            min={0}
            step={1}
            aria-describedby="edit-volume-hint"
            defaultValue={
              profile.expected_monthly_volume ? String(fromMinorUnits(profile.expected_monthly_volume)) : ""
            }
            className={`${input} mt-1`}
            data-testid="profile-input-volume"
          />
        </div>
      </div>
      <fieldset>
        <legend className={label}>{t("profile.channels")}</legend>
        <div className="mt-2 grid grid-cols-2 gap-2">
          {CHANNELS.map((channel) => (
            <label key={channel} className="flex min-h-11 items-center gap-2 text-stone-900">
              <input
                type="checkbox"
                name="channels"
                value={channel}
                defaultChecked={profile.channels.includes(channel)}
                className="size-5 accent-emerald-800"
                data-testid={`profile-input-channel-${channel}`}
              />
              {labelFor("channel", channel)}
            </label>
          ))}
        </div>
      </fieldset>
      <div>
        <label htmlFor="edit-web-url" className={label}>
          {t("profile.webUrl")}
        </label>
        <input
          id="edit-web-url"
          name="web_url"
          type="text"
          inputMode="url"
          maxLength={2048}
          spellCheck={false}
          defaultValue={profile.web_url ?? ""}
          className={`${input} mt-1`}
          data-testid="profile-input-web_url"
        />
      </div>
      <div className="flex flex-wrap gap-3">
        <button type="submit" className={primaryButton} disabled={busy} data-testid="profile-save">
          {busy ? t("profile.confirming") : t("profile.save")}
        </button>
        <button type="button" className={secondaryButton} disabled={busy} onClick={onCancel} data-testid="profile-cancel">
          {t("profile.cancel")}
        </button>
      </div>
    </form>
  );
}
