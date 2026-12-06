# EVE Phase 0 — Baseline, verification and decisions

**Date:** 2026-12-06. Prod queries were read-only (Supabase MCP, project `jfgofptx…`).

## 1. Prod baseline

| Measure | Value |
|---|---|
| Journeys created (non-school) | Jun 55, Jul 27, Aug 10, Sep 3, Nov 3 |
| Total AI spend recorded (`token_usage`) | Jul 145.5c, Aug 64.0c, Sep 21.6c, Oct 0.1c, Nov 7.4c |
| AI spend last 90 days by type | step_content 2.1c, journey_image 2.7c, journey 1.1c, quiz 1.1c, critic 0.3c, spark 0.3c |
| Active paid subscriptions | 4 (2 individual, 2 student, all Razorpay) |
| `visual_plans` all time | 90 (NATIVE_RENDER 38, NONE 29, TEXT_ONLY 23); **last one 2026-09-07** |
| `visual_learning_objects` | 41 (native_diagram 38, retrieved_image 2, interactive 1) |
| `visual_assets` | **0 rows** |
| `visual_events` | 31 (22 impressions, 9 interactions); last 2026-09-07 |
| Visual model config (DB) | planner `gpt-6-luna`, recipe `gpt-6-luna`, image `gpt-image-1-mini` |

**Reading:** traffic is very small, so cost caps are about safety, not current spend. The $50/month EVE floor is several hundred times current total AI spend.

## 2. Defects found

| # | Finding | Fix |
|---|---|---|
| F1 | No visual plans since 2026-09-07 although 5 journeys and 20 step-content rows were created later. Either the `VISUAL_*` flags were switched off on Railway prod, or the warm path stopped being used | Needs a look at Railway prod env (owner). Not changed in code |
| F2 | 2 `retrieved_image` VLOs exist with no `visual_assets` row, so they render nothing. VLO and asset are written in two separate transactions | Phase 1: write VLO + asset atomically |
| F3 | `visual_image_service` uploads without the `apikey` header that `image_service` gained for new `sb_secret` keys (d1751fb) | Phase 1 |
| F4 | `visual_planner` and `visual_recipe` model calls are never recorded as spend (no `record_usage`), so EVE spend is invisible | Phase 1: record in the EVE ledger |
| F5 | `COST_PER_IMAGE["gpt-image-1-mini"]` is 0.9c; OpenAI lists $0.011 (1.1c) for 1024x1024 medium. Step visuals use `low` quality, so they are over-costed | Phase 1: per-quality cost table |
| F6 | Image generation calls the OpenAI SDK through `_get_openai()` in two feature modules, bypassing the provider layer (blueprint rule C2) | Phase 1: `provider_service.generate_image()` |
| F7 | No company-wide AI-spend cap exists; only per-user plan budgets | Phase 1 governor + global alarm |

## 3. Revenue source for the caps

`revenue_30d` = monthly recurring revenue of active paid subscriptions (status `active`, plan not `free_trial`, with a Stripe or Razorpay reference), priced from `plan_configs` (`base_price_cents`, or `base_price_inr_paise` converted with `usd_inr_rate` from config for Razorpay). Coupons and trials count as zero. This is an estimate of revenue, which is enough for a cap; it avoids new payment-ledger tables.

## 4. Verification log

| Item | Blueprint claim | Verified | Date | Source |
|---|---|---|---|---|
| GPT-6 Luna price | $0.10 in / $0.50 out per M | Matches third-party trackers citing OpenAI; matches `COST_PER_TOKEN` | 2026-12-06 | [pricepertoken](https://pricepertoken.com/pricing-page/model/openai-gpt-6-luna), [OpenAI pricing](https://developers.openai.com/api/docs/pricing) |
| gpt-image-1-mini | (not in blueprint; our T2 model) | $0.011 per 1024x1024 medium. **Model page marked deprecated**, no retirement date found | 2026-12-06 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-image-1-mini), [community thread](https://community.openai.com/t/replacement-for-gpt-image-1-mini/1382424) |
| OpenAI moderation (omni) | needed for QA safety gate | Free, accepts text and images, rate limited | 2026-12-06 | [OpenAI moderation guide](https://developers.openai.com/api/docs/guides/moderation) |
| Cloudflare Workers AI free tier, Gemini region rule, Hugging Face | Free-tier image providers | **Not verified: not used** (D4 bans free tiers for learner traffic) | — | — |
| Video model prices, Sora 2 shutdown, open-weight licences | T4/T5 | **Deferred to Phase 8** | — | — |
| Platform posting APIs (Telegram, LinkedIn, Facebook) | Track B | **Deferred to Phase 6** | — | — |

**Risk to track:** gpt-image-1-mini deprecation. The adapter design lets the configured `visual_image` model change in the DB; the cost table needs the replacement model's price before switching.

## 5. Remotion spike

Skipped. D3 keeps T0 rendering client-side, so a server render worker is only needed for video (Phase 8).

## 6. Gate

- Decisions D1–D8 recorded (README section 6).
- Baseline recorded above.
- Budget numbers: 5% share, $50/month floor, $15/month Track B. Stored as DB config, changeable without a deploy. Treated as approved by "implement phase by phase"; change them in `eve_budget_config` at any time.

**Phase 0: done.**
