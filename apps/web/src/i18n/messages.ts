/**
 * All user-facing strings for the merchant app (en-US). Keep every string here so translations (de-DE, en-GB are
 * P1 per FR-1.8) only touch this file. Placeholders use `{name}` and are filled by `t()`.
 *
 * LEGAL REVIEW PENDING: the privacy notice and automated-decision notice copy below are placeholders written in plain
 * language. They must be replaced with legal-approved text before any non-sandbox launch (ADR-0014 is still Proposed).
 */
export const en = {
  "app.title": "OnboardKit",
  "app.tagline": "Start accepting payments. Tell us about your business in your own words.",
  "app.skipToContent": "Skip to main content",

  "privacy.heading": "Before you start: how we use your information",
  "privacy.showFull": "Read how we use your information",
  "privacy.draftBadge": "Draft notice, pending legal review",
  "privacy.collect":
    "We collect what you type here, any website or social profile you share, and your email if you choose to save your progress. We use it only to set up your payments account.",
  "privacy.sensitive":
    "We never ask for ID numbers or documents in this chat. If we need to verify your identity, you'll do that in a secure form run by our verification partner.",
  "privacy.automated":
    "Automated decisions: our system checks your details against published rules to decide whether your account can be approved right away. The software only declines an application by itself when the law requires it (for example, sanctions rules). Otherwise, if it can't approve you right away, a person reviews your application. You can ask for a human review of any decision.",
  "privacy.ai":
    "An AI assistant helps summarize what you tell us. It does not make the approval decision.",
  "privacy.rights":
    "You can ask us what we hold about you, or ask us to delete it. This is a sandbox: please use made-up test details, not real personal information.",

  "start.heading": "Tell us about your business",
  "start.descriptionLabel": "What does your business do?",
  "start.descriptionHint":
    "For example: what you sell, where, and how customers pay you. Plain words are fine.",
  "start.urlLabel": "Website or social profile (optional)",
  "start.urlHint": "For example instagram.com/yourshop or yourshop.com",
  "start.submit": "Start",
  "start.submitting": "Starting...",
  "start.errorEmpty": "Tell us a little about your business to get started.",
  "start.errorTooLong": "Please keep this under {max} characters.",
  "start.errorUrl": "That doesn't look like a web address. You can leave it blank.",
  "start.errorGeneric": "We couldn't start your application. Please try again.",

  "chat.heading": "Conversation",
  "chat.you": "You",
  "chat.agent": "OnboardKit assistant",
  "chat.sending": "Sending",
  "chat.failed": "Not sent.",
  "chat.retry": "Retry",
  "chat.thinking": "The assistant is replying...",
  "chat.inputLabel": "Reply to the assistant",
  "chat.inputHint": "Correct anything we got wrong, or add details.",
  "chat.send": "Send",
  "chat.empty": "Your conversation will appear here.",

  "profile.heading": "Here's what we understood",
  "profile.intro": "Please check this. Nothing happens until you confirm.",
  "profile.confirmedHeading": "Your confirmed business profile",
  "profile.businessName": "Business name",
  "profile.description": "What you do",
  "profile.industry": "Industry",
  "profile.segment": "Business type",
  "profile.country": "Country",
  "profile.channels": "Where you sell",
  "profile.webUrl": "Website or social profile",
  "profile.volume": "Expected monthly sales",
  "profile.notSet": "Not provided",
  "profile.confirm": "Yes, this is right",
  "profile.confirming": "Confirming...",
  "profile.edit": "Edit details",
  "profile.save": "Save and confirm",
  "profile.cancel": "Cancel",
  "profile.editHeading": "Edit your details",
  "profile.volumeHint": "In {currency}, whole amount",
  "profile.conflict": "Your details were just updated. Please review the latest version and confirm again.",
  "profile.error": "We couldn't confirm your details. Please try again.",
  "profile.countryRequired": "Please choose the country your business is based in, then confirm.",
  "profile.keepDrafted": "Keep as drafted",

  "segment.sole_prop": "Just me (sole proprietor)",
  "segment.smb": "Small or medium business",
  "segment.enterprise": "Large company",

  "channel.social": "Social media",
  "channel.in_person": "In person",
  "channel.website": "Website",
  "channel.invoice": "Invoices",
  "channel.platform": "Marketplace or platform",
  "channel.api": "API or app",

  "industry.retail_goods": "Retail goods",
  "industry.food_beverage": "Food and beverage",
  "industry.digital_creator": "Digital creator",
  "industry.professional_services": "Professional services",
  "industry.saas_software": "Software",
  "industry.travel_ticketing": "Travel and ticketing",
  "industry.cbd_nutraceutical": "CBD and supplements",
  "industry._unknown": "Something else",

  "country.US": "United States",
  "country.CA": "Canada",

  "claim.heading": "Save your progress",
  "claim.intro":
    "Add your email so you can come back to this application from any device. We'll send you a sign-in link.",
  "claim.emailLabel": "Email address",
  "claim.submit": "Send link",
  "claim.submitting": "Sending...",
  "claim.linkSent": "Check your inbox for a sign-in link.",
  "claim.claimed": "Your progress is saved to your email.",
  "claim.errorInvalid": "Please enter a valid email address.",
  "claim.error": "We couldn't save your email. Please try again.",

  "checks.heading": "Verifying your business",
  "checks.intro": "This usually takes a minute or two. You can leave this page and come back.",
  "checks.status.pending": "In progress",
  "checks.status.action_required": "Needs you",
  "checks.status.pass": "Done",
  "checks.status.warn": "Done",
  "checks.status.review": "Being reviewed",
  "checks.status.fail": "Being reviewed",
  "checks.status.needs_document": "Document needed",
  "checks.status.error": "Being reviewed",
  "checks.action": "Continue verification",
  "checks.actionHint": "Opens our verification partner's secure page in a new tab.",
  "checks.name.identity": "Identity",
  "checks.name.sanctions": "Compliance screening",
  "checks.name.web_presence": "Online presence",
  "checks.name.tax_id": "Tax ID",
  "checks.name.business_registration": "Business registration",
  "checks.name.business_number": "Business number",
  "checks.name.beneficial_owners": "Business owners",
  "checks.name.financial_statements": "Financial statements",
  "checks.name.product_lab_certificates": "Product certificates",
  "checks.name.refund_policy": "Refund policy",
  "checks.name.other": "Additional check",

  "decision.heading": "Decision",
  "decision.limit": "Monthly limit: {amount}",
  "decision.conditions": "Conditions",
  "decision.conditionsIntro":
    "Your account is approved with these conditions. They're standard for businesses like yours and protect you and your customers.",
  "decision.conditionHelp.rolling_reserve":
    "A rolling reserve means we hold back a small share of each payment for a set time, then pay it out to you automatically.",
  "decision.conditionHelp.payout_hold":
    "A payout hold means your first payouts arrive a little later than usual while your account is new.",
  "decision.humanReview": "You can ask for a person to review this decision at any time.",

  "appeal.heading": "Human review of this decision",
  "appeal.due": "A person will review your application and decide by {date}.",
  "appeal.statementsCount": "You've sent {count} of {max} statements.",
  "appeal.statementLabel": "Tell us anything that could change this decision",
  "appeal.statementHint":
    "For example, if you think we've mixed you up with another business. Please don't include ID numbers or documents. Up to {max} characters.",
  "appeal.submit": "Send to reviewer",
  "appeal.submitting": "Sending...",
  "appeal.sent": "Thanks. We've added this to your review.",
  "appeal.claimFirst":
    "To add details to your review, first save your progress with your email. This keeps what you tell us linked to you.",
  "appeal.claimButton": "Save my progress",
  "appeal.limitReached": "You've sent the most statements allowed. A person will review everything you've sent.",
  "appeal.errorEmpty": "Please write a few words before sending.",
  "appeal.errorClaim": "Please save your progress with your email first, then send your statement.",
  "appeal.errorClosed": "This review has already been decided, so we can't add more details.",
  "appeal.errorLimit": "You've sent the most statements allowed for this review.",
  "appeal.errorUnavailable": "There's no open review for this decision.",
  "appeal.errorInvalid": "Please shorten your statement and try again.",
  "appeal.error": "We couldn't send your statement. Please try again.",
  "appeal.outcome.upheld": "A person reviewed your application and the decision stays the same.",
  "appeal.outcome.overturned": "A person reviewed your application and changed the decision. See the next steps below.",
  "appeal.outcome.decided": "A person has reviewed your application.",

  "payment.heading": "Take your first payment",
  "payment.recommended": "Recommended for you",
  "payment.effort": "Setup: {effort}",
  "payment.timeToLive": "Time to go live: {time}",
  "payment.alternatives": "Other options",
  "payment.testIntro":
    "Send yourself a test payment of {amount}. This uses a sandbox, so no real money moves.",
  "payment.sendTest": "Send test payment",
  "payment.opensNewTab": "(opens in a new tab)",
  "payment.waiting": "Waiting for your test payment to arrive...",
  "payment.received": "Test payment of {amount} received.",
  "payment.preparing": "Preparing your payment link...",

  "live.heading": "You're live!",
  "live.body": "Your account is ready to accept payments.",
  "live.ttft": "Time to first transaction: {duration}",

  "status.in_review":
    "A member of our team is reviewing your application. We'll email you when there's an update.",
  "status.in_review.heading": "Your application is with our team",
  "status.in_review.next":
    "You don't need to do anything right now. This page updates by itself, and you can close it and come back.",
  "status.declined": "We can't open an account for this business.",
  "status.declined.heading": "We can't open an account",
  "status.declined.next": "If you have questions about this decision, contact our support team.",
  "status.declined.appeal": "A person will review this decision. You can add details for them above.",
  "status.waitlisted": "We don't support your business yet. We've added you to the waitlist.",
  "status.waitlisted.heading": "You're on the waitlist",
  "status.waitlisted.next":
    "You don't need to do anything else. Save your progress with your email if you'd like us to tell you when we can support your business.",
  "status.waitlisted.nextClaimed": "We'll email you when we can support your business. You don't need to do anything else.",

  "connection.reconnecting": "Connection lost. Reconnecting...",
  "connection.offline": "Live updates stopped. Refresh the page to continue.",

  "resume.missingHeading": "Continue your application",
  "resume.missingBody":
    "This link only works in the browser tab where you started, until you've saved your progress with your email. Use the sign-in link we emailed you, or start again.",
  "resume.startOver": "Start a new application",
  "resume.loading": "Loading your application...",
  "resume.error": "We couldn't load your application. Please try again.",
  "resume.retry": "Try again",

  "announce.draftReady": "Your draft profile is ready to review.",
  "announce.confirmed": "Profile confirmed. Verification has started.",
  "announce.checkDone": "{check}: {status}.",
  "announce.decided": "A decision is ready.",
  "announce.paymentLink": "Your test payment link is ready.",
  "announce.live": "You're live.",
  "announce.appealOpened": "A person will review this decision.",
  "announce.appealReceived": "Your statement was added to the review.",
  "announce.appealDecided": "The review of your decision is complete.",

  "duration.minutesSeconds": "{minutes} min {seconds} s",
  "duration.seconds": "{seconds} s",
} as const;

export type MessageKey = keyof typeof en;
export type Messages = Record<MessageKey, string>;

const catalogs: Readonly<Record<string, Messages>> = { "en-US": en };

export const DEFAULT_LOCALE = "en-US";

export function getMessages(locale: string = DEFAULT_LOCALE): Messages {
  return catalogs[locale] ?? en;
}

/** Look up a message and fill `{placeholders}`. Values are inserted as text, never as HTML. */
export function t(
  key: MessageKey,
  vars?: Readonly<Record<string, string | number>>,
  messages: Messages = en,
): string {
  const template = messages[key];
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in vars ? String(vars[name]) : match,
  );
}

/** Lookup for dynamic keys (e.g. a check name from the API) with a fallback key. */
export function tDynamic(key: string, fallback: MessageKey, messages: Messages = en): string {
  return key in messages ? messages[key as MessageKey] : messages[fallback];
}
