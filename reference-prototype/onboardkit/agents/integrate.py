"""Integrate agent: picks the fastest viable integration path and creates the first payment artifact."""
from __future__ import annotations

from ..models import Case
from ..packs import EffectivePolicy, PackRegistry
from ..providers.payments import PaymentsProvider

SNIPPETS = {
    "server_api": ('curl -X POST "$API_BASE/v2/checkout/orders" \\\n'
                   '  -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" \\\n'
                   '  -H "PayPal-Request-Id: <idempotency-key>" \\\n'
                   '  -d \'{"intent":"CAPTURE","purchase_units":[{"amount":{"currency_code":"{currency}",'
                   '"value":"10.00"}}]}\''),
    "hosted_checkout": '<script src="https://sandbox.onboardkit.dev/checkout.js" data-merchant="{case_id}"></script>',
}


class IntegrateAgent:
    def __init__(self, payments: PaymentsProvider):
        self.payments = payments

    def rank(self, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> list[dict]:
        seg = eff.segment.id
        prefs = eff.industry.integration_preferences
        ranked = []
        for opt in registry.integrations.values():
            channel_fit = len(set(opt.channels) & set(case.profile.channels))
            score = 2 * channel_fit + (1 if seg in opt.segments else -3)
            if opt.id in prefs:
                score += 2 - 0.5 * prefs.index(opt.id)
            ranked.append({"id": opt.id, "name": opt.name, "effort": opt.effort,
                           "time_to_live": opt.time_to_live, "description": opt.description, "score": score})
        return sorted(ranked, key=lambda o: o["score"], reverse=True)[:3]

    def run(self, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> dict:
        options = self.rank(case, eff, registry)
        primary = options[0]
        link = self.payments.create_payment_link(case.id, 1.00, eff.region.currency,
                                                 f"Test payment for {case.profile.business_name or case.id}")
        snippet = SNIPPETS.get(primary["id"], "").replace("{currency}", eff.region.currency).replace(
            "{case_id}", case.id)
        return {"recommended": options, "primary": primary["id"], "test_link": link, "snippet": snippet}
