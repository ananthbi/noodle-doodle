/**
 * Aliases over the generated OpenAPI types (`schema.d.ts`, produced by `pnpm gen:api`).
 * Nothing here is hand-written API shape: every alias points into the generated `components`.
 */
import type { components } from "./schema";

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
export type Money = Schemas["Money"];
export type Segment = Schemas["Segment"];
export type Channel = Schemas["Channel"];
export type Tier = Schemas["Tier"];
export type CaseStreamEvent = Schemas["CaseStreamEvent"];
export type CaseStreamEventType = CaseStreamEvent["type"];
export type ClaimStatus = Schemas["ClaimAccepted"]["claim_status"];
