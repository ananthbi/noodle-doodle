import type { ReactNode } from "react";
import type { ReviewCaseEvidence, ReviewSignal, ReviewerSummary } from "@/api/types";
import { t, tDynamic } from "@/i18n/messages";
import { tr } from "@/i18n/reviewMessages";
import { formatMoney } from "@/lib/format";
import { evidenceAnchorId, formatTimestamp, humanizeCode } from "@/lib/review";
import { badge, badgeTone, card, heading, linkText, tableCell, tableHead } from "../ui";
import { UntrustedText } from "./UntrustedText";

/**
 * Read-only evidence pack (FR-4.2). Every item carries its `evidence_ref` as a DOM anchor so advisory-summary
 * citations can link to it. All text renders as text nodes; merchant- and website-originated text is fenced.
 */

const INJECTION_SIGNAL = "prompt_injection_suspected";

function Section({
  id,
  title,
  testId,
  children,
  anchor,
}: {
  id: string;
  title: string;
  testId: string;
  children: ReactNode;
  anchor?: string;
}) {
  return (
    <section
      aria-labelledby={`${id}-heading`}
      className={card}
      data-testid={testId}
      id={anchor ? evidenceAnchorId(anchor) : undefined}
      tabIndex={anchor ? -1 : undefined}
    >
      <h2 id={`${id}-heading`} className={heading}>
        {title}
      </h2>
      {children}
    </section>
  );
}

function Fact({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <div className="py-1 sm:grid sm:grid-cols-[12rem_1fr] sm:gap-3">
      <dt className="font-medium text-stone-900">{label}</dt>
      <dd className="text-stone-900" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

const notSet = () => <span className="text-stone-700">{t("profile.notSet")}</span>;

function Code({ children }: { children: ReactNode }) {
  return (
    <code translate="no" className="break-all font-mono text-sm">
      {children}
    </code>
  );
}

export function ProfileSection({ pack }: { pack: ReviewCaseEvidence }) {
  const p = pack.profile;
  return (
    <Section id="evidence-profile" title={tr("review.evidence.profile")} testId="evidence-profile" anchor={p.evidence_ref}>
      <dl className="mt-2">
        <Fact label={t("profile.businessName")} testId="evidence-profile-business_name">
          {p.business_name ?? notSet()}
        </Fact>
        <Fact label={t("profile.industry")} testId="evidence-profile-industry">
          {p.industry_id ? tDynamic(`industry.${p.industry_id}`, "industry._unknown") : notSet()}{" "}
          <span className="text-sm text-stone-700">
            {tr("review.evidence.confidence", { value: Math.round(p.industry_confidence * 100) })}
            {p.industry_merchant_chosen ? ` · ${tr("review.evidence.merchantChosen")}` : ""}
          </span>
        </Fact>
        <Fact label={t("profile.segment")}>{p.segment ? tDynamic(`segment.${p.segment}`, "industry._unknown") : notSet()}</Fact>
        <Fact label={t("profile.country")}>{p.country ?? notSet()}</Fact>
        <Fact label={t("profile.channels")}>
          {p.channels.length > 0 ? p.channels.map((c) => tDynamic(`channel.${c}`, "industry._unknown")).join(", ") : notSet()}
        </Fact>
        <Fact label={t("profile.webUrl")} testId="evidence-profile-web_url">
          {p.web_url ? <Code>{p.web_url}</Code> : notSet()}
        </Fact>
        <Fact label={t("profile.volume")}>{p.expected_monthly_volume ? formatMoney(p.expected_monthly_volume) : notSet()}</Fact>
        <Fact label={tr("review.evidence.confirmedRevision")}>{p.confirmed_revision ?? notSet()}</Fact>
      </dl>
      {p.description ? (
        <div className="mt-3">
          <h3 className="font-medium text-stone-900">{t("profile.description")}</h3>
          <UntrustedText text={p.description} source={tr("review.untrusted.sourceMerchant")} testId="evidence-profile-description" />
        </div>
      ) : null}
    </Section>
  );
}

export function ChecksSection({ pack }: { pack: ReviewCaseEvidence }) {
  return (
    <Section id="evidence-checks" title={tr("review.evidence.checks")} testId="evidence-checks">
      {pack.checks.length === 0 ? (
        <p className="mt-2 text-stone-900">{tr("review.evidence.none")}</p>
      ) : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full border-collapse">
            <caption className="sr-only">{tr("review.evidence.checks")}</caption>
            <thead>
              <tr>
                <th scope="col" className={tableHead}>{tr("review.evidence.colCheck")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colResult")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colVendor")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colDetails")}</th>
              </tr>
            </thead>
            <tbody>
              {pack.checks.map((c) => (
                <tr
                  key={c.evidence_ref}
                  id={evidenceAnchorId(c.evidence_ref)}
                  tabIndex={-1}
                  data-testid={`evidence-check-${c.check}`}
                  data-status={c.status}
                >
                  <th scope="row" className={`${tableCell} font-medium`}>
                    {tDynamic(`checks.name.${c.check}`, "checks.name.other")}
                    <span className="block text-xs font-normal text-stone-700">
                      <Code>{c.check}</Code> · {tr("review.evidence.attempt", { n: c.attempt })}
                    </span>
                  </th>
                  <td className={tableCell}>
                    <span className={`${badge} ${checkTone(c.status)}`}>{humanizeCode(c.status)}</span>
                    {c.completed_at ? <span className="mt-1 block text-xs text-stone-700">{formatTimestamp(c.completed_at)}</span> : null}
                  </td>
                  <td className={tableCell}>
                    {c.provider ? <span className="block">{c.provider}{c.vendor_mode ? ` (${c.vendor_mode})` : ""}</span> : notSet()}
                    {c.vendor_ref ? (
                      <span className="block text-xs" data-testid="evidence-check-vendor-ref">
                        {tr("review.evidence.vendorRef")} <Code>{c.vendor_ref}</Code>
                      </span>
                    ) : null}
                  </td>
                  <td className={tableCell}>
                    <ul className="space-y-0.5 text-xs">
                      {c.match_score !== null && c.match_score !== undefined ? (
                        <li>{tr("review.evidence.matchScore", { value: c.match_score.toFixed(2) })}</li>
                      ) : null}
                      {c.secondary_attribute_match !== null && c.secondary_attribute_match !== undefined ? (
                        <li>
                          {tr("review.evidence.secondaryMatch")}{" "}
                          {c.secondary_attribute_match ? tr("review.yes") : tr("review.no")}
                        </li>
                      ) : null}
                      {c.category_match ? (
                        <li data-testid="evidence-check-category-match">
                          {tr("review.evidence.categoryMatch")} {humanizeCode(c.category_match)}
                        </li>
                      ) : null}
                      {c.reason_code ? (
                        <li>
                          {tr("review.evidence.reason")} <Code>{c.reason_code}</Code>
                        </li>
                      ) : null}
                      {c.error_code ? (
                        <li>
                          {tr("review.evidence.error")} <Code>{c.error_code}</Code>
                        </li>
                      ) : null}
                    </ul>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function checkTone(status: string): string {
  if (status === "pass") return badgeTone.ok;
  if (status === "fail" || status === "error") return badgeTone.danger;
  if (status === "pending" || status === "action_required") return badgeTone.neutral;
  return badgeTone.warn;
}

function SignalItem({ signal }: { signal: ReviewSignal }) {
  const injection = signal.code === INJECTION_SIGNAL;
  return (
    <li
      id={evidenceAnchorId(signal.evidence_ref)}
      tabIndex={-1}
      className="rounded-lg border border-stone-300 p-3"
      data-testid="evidence-signal"
      data-signal-code={signal.code}
      data-source-kind={signal.source_kind}
    >
      <p className="font-medium text-stone-900">
        {injection ? (
          <span className={`${badge} ${badgeTone.warn} mr-2`}>{tr("review.queue.injectionChip")}</span>
        ) : null}
        {humanizeCode(signal.code)} <span className="text-sm font-normal text-stone-700">(<Code>{signal.code}</Code>)</span>
      </p>
      <p className="mt-1 text-sm text-stone-800">
        {tr("review.evidence.signalSource", { kind: humanizeCode(signal.source_kind), detector: signal.detector })} ·{" "}
        {formatTimestamp(signal.detected_at)}
      </p>
      {signal.source_ref ? (
        <p className="mt-1 text-sm text-stone-800">
          {tr("review.evidence.sourceRef")} <Code>{signal.source_ref}</Code>
        </p>
      ) : null}
      {signal.source_url ? (
        <p className="mt-1 text-sm text-stone-800" data-testid="evidence-signal-url">
          {tr("review.evidence.sourceUrl")} <Code>{signal.source_url}</Code>
        </p>
      ) : null}
      {signal.untrusted_excerpt ? (
        <UntrustedText
          text={signal.untrusted_excerpt.text}
          truncated={signal.untrusted_excerpt.truncated}
          source={signal.source_url ?? humanizeCode(signal.source_kind)}
          testId="evidence-signal-excerpt"
        />
      ) : null}
      {injection ? (
        <p className="mt-2 text-sm font-medium text-stone-900" data-testid="signal-injection-note">
          {tr("review.evidence.injectionNote")}
        </p>
      ) : null}
    </li>
  );
}

export function SignalsSection({ pack }: { pack: ReviewCaseEvidence }) {
  return (
    <Section id="evidence-signals" title={tr("review.evidence.signals")} testId="evidence-signals">
      {pack.signals.length === 0 ? (
        <p className="mt-2 text-stone-900">{tr("review.evidence.none")}</p>
      ) : (
        <ul className="mt-3 space-y-3">
          {pack.signals.map((s) => (
            <SignalItem key={s.id} signal={s} />
          ))}
        </ul>
      )}
    </Section>
  );
}

export function RiskSection({ pack }: { pack: ReviewCaseEvidence }) {
  const risk = pack.risk;
  return (
    <Section
      id="evidence-risk"
      title={tr("review.evidence.risk")}
      testId="evidence-risk"
      {...(risk ? { anchor: risk.evidence_ref } : {})}
    >
      {!risk ? (
        <p className="mt-2 text-stone-900">{tr("review.evidence.none")}</p>
      ) : (
        <>
          <dl className="mt-2">
            <Fact label={tr("review.evidence.score")} testId="evidence-risk-score">
              {risk.risk_score}
            </Fact>
            <Fact label={tr("review.evidence.tier")} testId="evidence-risk-tier">
              {humanizeCode(risk.tier)}
            </Fact>
            <Fact label={tr("review.evidence.thresholds")}>
              {tr("review.evidence.thresholdValues", {
                auto: risk.thresholds.auto_approve_max,
                conditional: risk.thresholds.conditional_max,
              })}
            </Fact>
          </dl>
          {risk.items.length > 0 ? (
            <table className="mt-3 w-full border-collapse">
              <caption className="sr-only">{tr("review.evidence.riskItems")}</caption>
              <thead>
                <tr>
                  <th scope="col" className={tableHead}>{tr("review.evidence.colFactor")}</th>
                  <th scope="col" className={`${tableHead} text-right`}>{tr("review.evidence.colPoints")}</th>
                </tr>
              </thead>
              <tbody>
                {risk.items.map((item, index) => (
                  <tr key={`${item.code}-${index}`} data-testid="evidence-risk-item">
                    <th scope="row" className={`${tableCell} font-normal`}>
                      <Code>{item.code}</Code>
                    </th>
                    <td className={`${tableCell} text-right tabular-nums`}>{item.points}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {risk.reason_codes.length > 0 ? (
            <p className="mt-3 text-sm text-stone-900">
              {tr("review.evidence.reasonCodes")}{" "}
              {risk.reason_codes.map((code, index) => (
                <span key={code}>
                  {index > 0 ? ", " : ""}
                  <Code>{code}</Code>
                </span>
              ))}
            </p>
          ) : null}
        </>
      )}
    </Section>
  );
}

export function PolicySection({ pack }: { pack: ReviewCaseEvidence }) {
  const policy = pack.policy;
  return (
    <Section id="evidence-policy" title={tr("review.evidence.policy")} testId="evidence-policy" anchor={policy.evidence_ref}>
      <dl className="mt-2">
        <Fact label={tr("review.evidence.bundleVersion")} testId="evidence-policy-version">
          <Code>{policy.bundle_version}</Code>
        </Fact>
        <Fact label={tr("review.evidence.bundleHash")}>
          <Code>{policy.bundle_hash}</Code>
        </Fact>
        <Fact label={tr("review.evidence.pinnedAt")}>{policy.pinned_at ? formatTimestamp(policy.pinned_at) : notSet()}</Fact>
        <Fact label={tr("review.evidence.requiredChecks")}>
          {policy.required_checks.map((c) => tDynamic(`checks.name.${c}`, "checks.name.other")).join(", ") || notSet()}
        </Fact>
        <Fact label={tr("review.evidence.reviewSla")}>{tr("review.evidence.hours", { n: policy.review_sla_hours })}</Fact>
        <Fact label={tr("review.evidence.appealSla")}>
          {tr("review.evidence.businessDays", { n: policy.appeal_sla_business_days })}
        </Fact>
      </dl>
    </Section>
  );
}

export function DecisionsSection({ pack }: { pack: ReviewCaseEvidence }) {
  return (
    <Section id="evidence-decisions" title={tr("review.evidence.decisions")} testId="evidence-decisions">
      {pack.decisions.length === 0 ? (
        <p className="mt-2 text-stone-900">{tr("review.evidence.none")}</p>
      ) : (
        <ol className="mt-3 space-y-2">
          {pack.decisions.map((d) => (
            <li
              key={d.id}
              id={evidenceAnchorId(d.evidence_ref)}
              tabIndex={-1}
              className="rounded-lg border border-stone-300 p-3 text-sm text-stone-900"
              data-testid="evidence-decision"
              data-tier={d.tier}
              data-decided-by-kind={d.decided_by_kind}
            >
              <p className="font-medium">
                {humanizeCode(d.tier)} ·{" "}
                {d.decided_by_kind === "analyst"
                  ? tr("review.evidence.byAnalyst", { subject: d.decided_by })
                  : tr("review.evidence.byEngine")}
                {d.legal_prohibition ? ` · ${tr("review.evidence.legalProhibition")}` : ""}
              </p>
              <p className="mt-1 text-stone-800">
                {formatTimestamp(d.created_at)} · <Code>{d.bundle_version}</Code>
                {d.monthly_limit ? ` · ${t("decision.limit", { amount: formatMoney(d.monthly_limit) })}` : ""}
              </p>
              {d.reason_codes.length > 0 ? (
                <p className="mt-1">
                  {tr("review.evidence.reasonCodes")} <Code>{d.reason_codes.join(", ")}</Code>
                </p>
              ) : null}
              {d.condition_codes.length > 0 ? (
                <p className="mt-1">
                  {t("decision.conditions")}: <Code>{d.condition_codes.join(", ")}</Code>
                </p>
              ) : null}
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}

export function AppealSection({ pack }: { pack: ReviewCaseEvidence }) {
  const appeal = pack.appeal;
  if (!appeal) return null;
  return (
    <Section id="evidence-appeal" title={tr("review.evidence.appeal")} testId="evidence-appeal">
      <dl className="mt-2">
        <Fact label={tr("review.evidence.appealStatus")} testId="evidence-appeal-status">
          {humanizeCode(appeal.status)}
          {appeal.outcome ? ` · ${humanizeCode(appeal.outcome)}` : ""}
        </Fact>
        <Fact label={tr("review.evidence.appealOpened")}>{formatTimestamp(appeal.opened_at)}</Fact>
        <Fact label={tr("review.evidence.appealDue")}>{formatTimestamp(appeal.due_at)}</Fact>
        <Fact label={tr("review.evidence.appealedDecision")}>
          <Code>{appeal.appealed_decision_id}</Code>
        </Fact>
      </dl>
      <h3 className="mt-3 font-medium text-stone-900">{tr("review.evidence.statements")}</h3>
      {appeal.statements.length === 0 ? (
        <p className="mt-1 text-stone-900" data-testid="evidence-appeal-no-statements">
          {tr("review.evidence.noStatements")}
        </p>
      ) : (
        <ol className="mt-1 space-y-3">
          {appeal.statements.map((s) => (
            <li key={s.id} id={evidenceAnchorId(s.evidence_ref)} tabIndex={-1} data-testid="appeal-statement">
              <UntrustedText
                text={s.text}
                source={tr("review.untrusted.sourceStatement", { when: formatTimestamp(s.submitted_at) })}
                testId="appeal-statement-text"
              />
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}

export function AuditSection({ pack }: { pack: ReviewCaseEvidence }) {
  const trail = pack.audit_trail;
  return (
    <Section id="evidence-audit" title={tr("review.evidence.audit")} testId="evidence-audit">
      <details className="mt-2">
        <summary className={`${linkText} cursor-pointer`} data-testid="evidence-audit-toggle">
          {tr("review.evidence.auditToggle", { count: trail.entries.length, total: trail.total })}
        </summary>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full border-collapse">
            <caption className="sr-only">{tr("review.evidence.audit")}</caption>
            <thead>
              <tr>
                <th scope="col" className={tableHead}>#</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colWhen")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colActor")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colAction")}</th>
                <th scope="col" className={tableHead}>{tr("review.evidence.colObject")}</th>
              </tr>
            </thead>
            <tbody>
              {trail.entries.map((entry) => (
                <tr key={entry.seq} id={evidenceAnchorId(entry.evidence_ref)} tabIndex={-1} data-testid="evidence-audit-entry">
                  <td className={`${tableCell} tabular-nums`}>{entry.seq}</td>
                  <td className={tableCell}>{formatTimestamp(entry.occurred_at)}</td>
                  <td className={tableCell}>
                    {humanizeCode(entry.actor_type)} <Code>{entry.actor_id}</Code>
                  </td>
                  <td className={tableCell}>
                    <Code>{entry.action}</Code>
                  </td>
                  <td className={tableCell}>
                    {entry.object_type} <Code>{entry.object_id}</Code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {trail.truncated ? <p className="mt-2 text-sm text-stone-800">{tr("review.evidence.auditTruncated")}</p> : null}
      </details>
    </Section>
  );
}

/**
 * Advisory reviewer summary (P1, ADR-0001/ADR-0015). Clearly labelled advisory, never pre-selects anything in the
 * decision form, and every claim links to the evidence it cites; unresolvable citations are marked.
 */
export function AdvisorySummary({ summary, refs }: { summary: ReviewerSummary; refs: ReadonlySet<string> }) {
  return (
    <section
      aria-labelledby="advisory-heading"
      className="rounded-xl border-2 border-sky-700 bg-sky-50 p-5"
      data-testid="advisory-summary"
      data-generator={summary.generator}
    >
      <h2 id="advisory-heading" className={heading}>
        <span className={`${badge} ${badgeTone.info} mr-2`} data-testid="advisory-label">
          {tr("review.advisory.badge")}
        </span>
        {tr("review.advisory.heading")}
      </h2>
      <p className="mt-2 text-sm text-stone-900">{tr("review.advisory.disclaimer")}</p>
      {summary.claims.length === 0 ? (
        <p className="mt-2 text-stone-900">{tr("review.advisory.noClaims")}</p>
      ) : (
        <ul className="mt-3 space-y-2">
          {summary.claims.map((claim, index) => (
            <li key={index} className="text-stone-900" data-testid="advisory-claim">
              <span className="whitespace-pre-wrap">{claim.text}</span>{" "}
              <span className="text-sm">
                {tr("review.advisory.cites")}{" "}
                {claim.citations.map((ref, i) => (
                  <span key={`${ref}-${i}`}>
                    {i > 0 ? ", " : ""}
                    {refs.has(ref) ? (
                      <a href={`#${evidenceAnchorId(ref)}`} className={linkText} data-testid="advisory-citation" data-ref={ref} data-resolved="true">
                        {ref}
                      </a>
                    ) : (
                      <span data-testid="advisory-citation" data-ref={ref} data-resolved="false">
                        {ref} ({tr("review.advisory.unresolved")})
                      </span>
                    )}
                  </span>
                ))}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-3 text-xs text-stone-800">
        {tr("review.advisory.meta", {
          generator: summary.generator,
          model: summary.model ?? "-",
          prompt: summary.prompt_version,
          when: formatTimestamp(summary.generated_at),
        })}
        {summary.dropped_claims > 0 ? ` ${tr("review.advisory.dropped", { count: summary.dropped_claims })}` : ""}
      </p>
    </section>
  );
}
