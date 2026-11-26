# Industry analysis: agentic merchant onboarding (Nov 2026)

**Purpose:** position OnboardKit against the market, so every design choice reinforces a clear point of
differentiation. OnboardKit is a reference implementation and portfolio project, not a commercial product. The
analysis is framed the way a payments company would evaluate building this capability in-house.

Figures are vendor-reported or from secondary sources unless noted. Verify before quoting externally.

---

## 1. Why onboarding matters now

- **Cost gap:** the average bank spends about $496 to onboard a merchant vs. $214 at PayTechs, per the Capgemini World
  Payments Report 2026 as cited by Moveo AI ([source](https://moveo.ai/blog/merchant-onboarding-automation-payment-processing)).
- **Churn from slow onboarding:** Fenergo's 2025 Financial Crime Industry Trends report found that 70% of financial
  institutions lost clients in the past year due to slow or inefficient onboarding
  ([source](https://www.oneindia.com/in-the-news/modern-merchant-onboarding-large-banks-smb-isv-challenges-solutions-012-8148509.html)).
- **Merchant expectations:** Mastercard's digital merchant onboarding report notes that merchants weigh onboarding
  speed and simplicity when choosing an acquirer, with attrition around 25% when expectations aren't met
  ([source](https://www.mastercard.com/content/dam/mccom/shared/business/mastercad-services/mastercard-services-com/other/Mastercard_Digital_Merchant_Onboarding_report_April_2024.pdf)).
- **Root cause is design, not regulation:** Stripe's guidance argues onboarding friction usually stems from poor
  sequencing and presentation of required checks rather than the obligations themselves
  ([source](https://stripe.com/ie/resources/more/reducing-seller-onboarding-friction)). Common abandonment drivers:
  slow approvals, repeated document requests, no status visibility
  ([source](https://moveo.ai/blog/merchant-onboarding-automation-payment-processing)).

## 2. Landscape

### A. Payment platforms with embedded onboarding
| Player | Approach | Strengths | Gaps OnboardKit targets |
|---|---|---|---|
| **Stripe Connect** | Hosted/embedded onboarding running KYC, KYB and sanctions through a single integration | Breadth, polish, global coverage | Form-led; policy owned by Stripe, not configurable per platform vertical; little "why" exposed to operators |
| **Adyen for Platforms** | Hosted onboarding + KYC APIs | Enterprise grade, global | Same: platform-controlled policy, form-first UX |
| **PayPal** | Merchant onboarding across PayPal/Braintree; agentic commerce products (Agent Ready, Store Sync) | Two-sided network scale, brand trust | Opportunity: a conversational, policy-as-config onboarding layer across segments and regions |

### B. Identity and verification vendors (the building blocks)
| Vendor | Role | Notes |
|---|---|---|
| **Persona** | KYC + KYB, case management | Self-serve sandbox key; KYB via API with built-in review cases ([docs](https://docs.withpersona.com/integration-guide-kyb-via-api)) |
| **Middesk** | US KYB (Secretary of State, IRS TIN) | Asynchronous API; sandbox with trigger values ([docs](https://docs.middesk.com/quickstart)) |
| **Plaid IDV, Socure, Didit, Footprint** | KYC/identity | Pricing and access models vary widely, e.g. Didit publishes per-check pricing with a monthly free allowance ([source](https://didit.me/switch/plaid-alternative/)) |
| **Alloy, Taktile** | Decisioning/orchestration | Rules + data orchestration across vendors |
| **OpenSanctions, ComplyAdvantage** | Sanctions/PEP | OpenSanctions bills its `/match` API per query and offers trial credits ([source](https://www.opensanctions.org/faq/api/metering/)) |

### C. AI-agent compliance startups (back-office focus)
| Company | Focus | Signal |
|---|---|---|
| **Parcha** | AI agents for KYC/KYB reviews, EDD, merchant categorization | Ships 12+ preconfigured agents ([source](https://yespress.io/grep.md)) |
| **Taktile** | AI agents that collect evidence and move KYB cases forward with controls; KYBench benchmark | ([source](https://taktile.com/ai-agents-kyb-onboarding)) |
| **Vivox AI** | Explainable KYB agents for merchant onboarding | Reports due diligence time falling from ~60 to < 15 min at TransferMate ([source](https://thepaypers.com/crypto-web3-and-cbdc/news/colibrix-one-selects-vivox-ai-to-automate-merchant-kyb-checks)) |
| **Greenlite, Arva AI, AiPrise** | AI compliance / KYB automation | Active funding and launches in 2025–2026 |

### D. Fintechs building in-house
- **Brex** rebuilt onboarding as an AI-native, multi-agent system emphasizing deterministic execution, replayable
  pipelines and auditability, and says most eligible businesses now onboard in minutes
  ([source](https://www.brex.com/journal/rebuilding-onboarding-ai-native)).
- System integrators (e.g. Persistent) market agentic onboarding frameworks; AWS Marketplace lists multi-agent
  merchant onboarding solutions ([source](https://aws.amazon.com/marketplace/pp/prodview-7z7ln2vi34vve)).

**Read-out:** agentic KYB is becoming table stakes in the *back office*. The open space is joining the
**merchant-facing experience**, **policy-as-config with simulation**, and **regulation-ready human oversight**
into one platform measured on *time to first transaction*.

## 3. Competitive matrix

| Capability | Stripe / Adyen hosted | KYB vendors (Persona, Middesk) | AI compliance agents (Parcha, Taktile, Vivox) | **OnboardKit** |
|---|---|---|---|---|
| Merchant-facing conversational intake | ✗ (forms) | ✗ (flows/SDKs) | ✗ (analyst-facing) | **✓** |
| Pre-fills from public web presence | Partial | Partial (business lookup) | ✓ (research agents) | **✓**, with injection defense |
| Policy configurable per region × industry × segment | ✗ (provider-owned) | Partial (rulesets) | Partial | **✓** YAML packs |
| Simulate a policy change before shipping | ✗ | ✗ | Partial | **✓** activation, loss, review FTE |
| Deterministic, versioned decisions | Opaque | ✓ | Varies | **✓** policy engine; LLM never decides |
| Human-only adverse decisions + appeal (Art. 22 / ADMT-ready) | Unknown | Customer-defined | Customer-defined | **✓** by design |
| Integration path + first transaction in the same flow | ✓ | ✗ | ✗ | **✓** TTFT north star |
| Activation agent with holdout measurement | ✗ | ✗ | ✗ | **✓** |
| Vendor-agnostic | ✗ | n/a | Partial | **✓** provider interfaces |

## 4. Differentiation (what to emphasize in demos and interviews)

1. **One agent for the merchant, a policy engine for the decision.** The UX of a concierge with the auditability of a
   rules engine. "The model proposes, the policy decides."
2. **Onboarding as a platform, not a flow.** New market or vertical = config + simulation + four-eyes approval.
   That's the shared-capability story enterprise payments companies need across business units.
3. **Measured on activation, not approval.** TTFT is the north star; integration and the first payment are in scope.
4. **Regulation-ready by design.** Human review on adverse outcomes, ADMT notices, crypto-shredding, RoPA-as-code,
   OWASP LLM/Agentic controls with CI-gated evals.
5. **Built for the operating rhythm.** Simulation output maps directly to business-review metrics (activation,
   expected loss, analyst capacity), which ties product decisions to P&L.

## 5. Risks to the thesis
- Incumbents can add conversational layers quickly. The moat is the policy platform + operating mechanisms, not the chat UI.
- Vendor costs per check shape unit economics. The simulator should include per-check cost (P1).
- Regulators may scrutinize AI in onboarding. The human-adverse-decision stance and evals are the mitigation.
