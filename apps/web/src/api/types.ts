/**
 * Aliases over the generated OpenAPI types (`schema.d.ts`, produced by `pnpm gen:api`).
 * Nothing here is hand-written API shape: every alias points into the generated `components` or `paths`.
 */
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type CaseView = Schemas["CaseView"];
export type CaseStatus = Schemas["CaseStatus"];
export type CheckView = Schemas["CheckView"];
export type CheckName = Schemas["CheckName"];
export type CheckStatus = Schemas["CheckStatus"];
export type DecisionView = Schemas["DecisionView"];
export type IntegrationRecommendation = Schemas["IntegrationRecommendation"];
export type PaymentView = Schemas["PaymentView"];
export type MerchantProfileView = Schemas["MerchantProfileView"];
export type ProfileEdits = Schemas["ProfileEdits"];
export type Session = Schemas["Session"];
export type Problem = Schemas["Problem"];
export type ProblemCode = Schemas["ProblemCode"];
export type FieldError = Schemas["FieldError"];
export type Money = Schemas["Money"];
export type Segment = Schemas["Segment"];
export type Channel = Schemas["Channel"];
export type Tier = Schemas["Tier"];
export type CaseStreamEvent = Schemas["CaseStreamEvent"];
export type CaseStreamEventType = CaseStreamEvent["type"];
export type ClaimStatus = Schemas["ClaimAccepted"]["claim_status"];

// M2: merchant appeals
export type AppealView = Schemas["AppealView"];
export type AppealAccepted = Schemas["AppealAccepted"];

// M2: reviewer console (staffBearer)
export type ReviewKind = Schemas["ReviewKind"];
export type SlaState = Schemas["SlaState"];
export type ReviewQueueItem = Schemas["ReviewQueueItem"];
export type ReviewQueuePage = Schemas["ReviewQueuePage"];
export type ReviewQueueQuery = NonNullable<paths["/v1/review/cases"]["get"]["parameters"]["query"]>;
export type ReviewCaseEvidence = Schemas["ReviewCaseEvidence"];
export type ReviewProfile = Schemas["ReviewProfile"];
export type ReviewCheck = Schemas["ReviewCheck"];
export type ReviewSignal = Schemas["ReviewSignal"];
export type UntrustedExcerpt = Schemas["UntrustedExcerpt"];
export type RiskBreakdown = Schemas["RiskBreakdown"];
export type PinnedPolicy = Schemas["PinnedPolicy"];
export type DecisionRecord = Schemas["DecisionRecord"];
export type ApprovalOptions = Schemas["ApprovalOptions"];
export type ConditionOption = Schemas["ConditionOption"];
export type ReviewAppeal = Schemas["ReviewAppeal"];
export type AuditTrailSummary = Schemas["AuditTrailSummary"];
export type ReviewerSummary = Schemas["ReviewerSummary"];
export type PendingProposal = Schemas["PendingProposal"];
export type EvidenceRef = Schemas["EvidenceRef"];
export type SummaryAgreement = Schemas["SummaryAgreement"];
export type ReviewAssignment = Schemas["ReviewAssignment"];
export type ReviewDecisionRequest = Schemas["ReviewDecisionRequest"];
export type ApproveReviewDecision = Schemas["ApproveReviewDecision"];
export type DeclineReviewDecision = Schemas["DeclineReviewDecision"];
export type ReviewDecisionResult = Schemas["ReviewDecisionResult"];
export type ConfirmReviewDecisionRequest = Schemas["ConfirmReviewDecisionRequest"];
export type AppealDecisionRequest = Schemas["AppealDecisionRequest"];
export type AppealDecisionResult = Schemas["AppealDecisionResult"];
