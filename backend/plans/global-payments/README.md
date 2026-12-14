# Global Payments — Gap Analysis and Plan

**Source:** `ECALT Global Payments Blueprint — Razorpay, End to End.pdf` (CTO blueprint v1.0, 12 Dec 2026, sections 1–20, scenarios S1–S24, epics E1–E12).
**Compared against:** this repo on `feature/dev` as of 2026-12-13.
**Stack constraint (decided 2026-12-13):** no AWS. Frontend on Vercel, API and background work on Railway, data in Supabase Postgres. Every AWS piece in the blueprint is mapped onto that stack (section 3).
**Status:** plan reviewed 2026-12-13 (D1, D4, D5, D5b, D7 decided; D6 built, see [tax.md](tax.md)). Hotfix H live on prod (PR #45, master 83938dc). P0 not started.

### Pending tasks

| # | Task | Owner | Blocks |
|---|---|---|---|
| T1 | **Razorpay: register `https://ecalt-dev.vercel.app` as a website on the test-mode account** (Dashboard → Test mode → Account & Settings → website details; or ask Razorpay support to whitelist it for key `rzp_test_StPjb40VMrIlPb`). Checkout on dev fails today with `BAD_REQUEST_ERROR` "Payment blocked as website does not match registered website(s)" (`payment_risk_check_failed`, seen 2026-12-14). Always test on this stable alias, not per-deploy preview URLs | User (Razorpay Dashboard) | Any test-mode payment on dev |
| T2 | After T1: run a test-mode Razorpay checkout on dev (verify route + capture wait, GST invoice issued) | Claude | — |
| T3 | Before launch: production domain registered on the **live** Razorpay account | User | Live payments, international enablement |
| T5 | **Razorpay: request International payments** (Account & Settings → International payments → Activate, or ask support). Banking-partner approval; without it USD plans can't be created and foreign cards are refused | User (Razorpay Dashboard) | `PAYMENT_GATEWAY=razorpay` on prod |
| T6 | After T5: Admin → Pricing Plans → Provision (Razorpay) for each paid plan, which now also creates the USD plan (`razorpay_usd_error` in the answer if international is still off); then set `PAYMENT_GATEWAY=razorpay` on prod | Claude | Selling abroad |
| T4 | GST go-live checklist ([tax.md](tax.md)): CA sign-off, LUT, price decision, migration 033 on prod, Railway prod env, webhook events | User + Claude | GST on prod |


---

## 0. Decisions

| # | Decision | Answer | Notes |
|---|---|---|---|
| D1 | Provider / region | ~~Stripe stays~~ **Superseded by D1b** (2026-12-14) | — |
| D1b | Provider / region | **Decided 2026-12-14: Razorpay for everything "for now".** India pays INR, everyone else USD, both on Razorpay. Stripe code stays, switched by `PAYMENT_GATEWAY` (`auto` = Razorpay India + Stripe elsewhere; `razorpay` = Razorpay for all). The parental card check moves to Razorpay too (INR 1 / USD 1, refunded at once) | Needs Razorpay **international payments** approved (banking-partner review) before customers abroad can pay. Until then keep production on `auto`. USD needs a second Razorpay plan per tier (`plan_configs.razorpay_plan_id_usd`, migration 034) |
| D5 | Products | **Decided: both** subscriptions and one-time purchases | What we sell one-time is still open (D5b) |
| D2 | Capture mode | Recommend **auto-capture** (Razorpay default; Stripe default) | Nothing needs a pre-capture check |
| D3 | Entitlement trigger | **Captured money only** (`payment.captured` / `order.paid`; Stripe `checkout.session.completed` with `payment_status=paid`, `invoice.paid`) | Never `authorized`, never the browser |
| D4 | Refund and grace policy | **Decided 2026-12-13:** subscription grace 7 days; a full refund revokes access when the refund is created; a partial refund keeps access | Needs to be published in Terms before go-live |
| D5b | One-time catalogue | **Decided 2026-12-13:** (1) **Annual and 1-month passes**: a plan for a fixed period, paid once, no mandate; (2) **AI credit top-ups** that reuse the coupon-credit mechanism (`coupon_redemptions.credit_applied_cents` + `credit_expires_at`). Single-course purchases deferred: there is no paid course catalogue, and schools are invoiced B2B | Passes matter most in India, where UPI/card mandates fail more often and recurring charges carry RBI pre-debit and AFA rules. Drives the `products` rows and entitlement kinds in Phase 4 |
| D6 | Tax | **Built 2026-12-14 for an India-registered ECALT** (GST invoices, credit notes, GSTR-1 reports) behind `GST_ENABLED`: see [tax.md](tax.md). CA still to confirm the VERIFY items there | The code stores tax as its own ledger line and keeps prices tax-inclusive, so any outcome fits |
| D7 | Who may pay | **Decided 2026-12-13: adults only** (18+ by birth year in the account holder's jurisdiction). Teens 13–17 with their own login get a "ask a parent" screen that sends the parent a link | Blueprint S24. Today any account holder with the parent PIN can pay, including a teen account with no profiles |

---

## 1. Fix now (before any of the phases)

These are bugs in today's Razorpay code, found while doing the gap analysis.

1. **The client chooses the plan it gets.** `POST /subscriptions/razorpay/verify` grants `body.plan_id`, which comes from the browser. The signature proves the payment belongs to the order or subscription, but nothing checks that the order or subscription was for that plan. Someone who pays for the cheapest plan can post `plan_id: "family"` and receive it. **Fix:** read `plan_id` from the order's or subscription's `notes` (fetched from Razorpay) or from our own record of the order, and ignore the body field.
2. **The subscription flow trusts the signature alone.** The order flow fetches the payment and requires `captured`. The subscription flow does not fetch anything. **Fix:** fetch the subscription and its latest payment and require a captured payment before granting.
3. **A one-time order grants a plan forever.** The order fallback upserts `status='active'` with no `current_period_end`, and nothing ever expires it. **Fix:** set a period end (one month for a monthly plan), and stop selling plans through the fallback once every plan has a `razorpay_plan_id`.
4. **Razorpay subscriptions end silently.** `total_count: 12` means Razorpay completes the subscription after 12 charges, but `subscription.completed`, `halted` and `pending` are not handled, so our row stays `active` with free access after that.
5. **Stripe has no grace.** `customer.subscription.updated` writes `past_due` and `get_user_plan` only counts `active`/`trialing`, so one failed renewal cuts the parent off immediately. `invoice.payment_failed` is not handled.
6. **An unknown Stripe price grants `individual`.** `_stripe_price_to_plan` falls back to `individual` on any miss or DB error. It should refuse and log.
7. Smaller: a bad webhook signature returns 400 (blueprint: 401); Razorpay checkout sends no phone in `prefill`; the 10-minute idempotency window on `create_razorpay_order` can hand a second checkout an order whose payment already failed.

Items 1 and 2 are worth shipping as a hotfix on their own; they are small and change no schema.

---

## 2. What exists today

| Area | Today | Blueprint |
|---|---|---|
| Provider code | `razorpay_service.py` (plans, subscriptions, orders, signatures), `stripe_service.py` (plan provisioning), Stripe calls inline in `endpoints/subscriptions.py` | One `pay` port; only adapters import SDKs |
| Checkout | `POST /subscriptions/checkout`: `cf-ipcountry` → `IN` gets Razorpay, everyone else Stripe Checkout (subscription mode). Prices from `plan_configs` (`stripe_price_id`, `base_price_inr_paise`) | Local intent with Idempotency-Key, price book per currency |
| Confirmation | Razorpay: browser handler → `/razorpay/verify`. Stripe: redirect → `/sync` pulls the session | Browser is a hint; webhook + fetch are truth |
| Webhooks | Razorpay: 3 events, processed inline. Stripe: 3 subscription events, inline. No dedupe, no ordering, no retries | Inbox with unique event id, ordered workers, dead-letter + replay |
| State | One `subscriptions` row per uid (status, period, provider ids). Access = `status IN ('active','trialing')` in `get_user_plan` | Intent state machine, immutable ledger, entitlements |
| Refunds, disputes, dunning, reconciliation, settlements | None | Full services |
| Notifications | None for payments | Receipt, failure, refund, dunning messages |
| Admin | Plans tab (provision Stripe/Razorpay plans), Revenue tab | Refund approvals, payments health, reconciliation queue |
| Tests | `test_payment_gateway_parity.py` (budget + upsert parity) | Contract tests, chaos harness, S1–S24 |

What we keep: `plan_configs` (budgets, seats), `subscriptions` as the row `get_user_plan` reads, the family/profile plan sharing, `check_budget`, the region split, and the parity rule (both providers behave the same for the learner).

---

## 3. Blueprint → ECALT stack

| Blueprint | ECALT |
|---|---|
| Lambda + API Gateway ingress | The FastAPI routes on Railway: `/api/v1/payments/webhooks/razorpay` and `/api/v1/payments/webhooks/stripe`. Configure both providers to call the **Railway domain directly**, not through the Vercel rewrite, so the raw body is untouched and ack latency stays low |
| SQS FIFO + DLQ | `payment_events` table (the inbox) worked by a payment worker. Ordering per aggregate: the worker takes `pg_try_advisory_xact_lock(hashtext(aggregate_id))` and only processes the oldest pending event of that aggregate. Failures back off; after 8 attempts the row is `dead` (the DLQ) and an admin replay endpoint re-queues it |
| Worker fleet | One worker thread in the leader process (`core/leader.py`), started like `school_jobs.start_worker()`. Polls every second, plus a `NOTIFY` wake-up on insert |
| Sweepers / reconciliation | APScheduler jobs in `scheduler.py` (prod only): stuck intents (every 5 min), webhook-gap backfill (hourly, 48 h window), daily reconcile (02:30), settlement matcher (daily), grace expiry (hourly) |
| Outbox | `payment_outbox` rows written in the same transaction as the state change. The worker hands them to the notification and entitlement code. Receipts are transactional: they **bypass** the marketing caps and quiet hours in `notification_service` and are sent straight through `email_service`, so the notification-queue backlog (feature-improvements P0) cannot delay them |
| Secrets Manager | Railway environment variables, separate per environment. Rotation: `RAZORPAY_WEBHOOK_SECRET` + `RAZORPAY_WEBHOOK_SECRET_PREV` (and the same for Stripe), both accepted for at least 25 h |
| WAF / IP allow-list | Signature is the control. Optional app-level check of `X-Real-IP` against Razorpay's published webhook IPs, logged first and enforced later. slowapi limit on the routes |
| Dynatrace / Geneos | Sentry + structured logs (`payments.*` event names) + an admin **Payments health** view. Paging alerts go out by Brevo email to admins, as `ai_alert_service` does today |
| ESLint/CI gate on the SDK | A pytest test that walks `app/` with `ast` and fails if `razorpay` or `stripe` is imported outside `app/services/payments/adapters/` |
| Sandbox / tunnels | Razorpay and Stripe test mode point at the **Railway dev** URL (`ecalt-api-dev.up.railway.app`); no ngrok needed |
| Staging exit criteria | Railway dev + Supabase dev project + test keys, with a Playwright E2E per feature against the Vercel dev deployment |

---

## 4. Target design

### 4.1 Modules

```
app/services/payments/
  money.py            # Money(amount_minor:int, currency:str); exponent table; no floats
  ports.py            # PaymentProvider protocol: create_order/checkout, fetch_payment,
                      # fetch_order, capture, refund, list_refunds, fetch_subscription,
                      # cancel_subscription, verify_checkout_signature, verify_webhook
  adapters/razorpay.py
  adapters/stripe.py  # the only two modules allowed to import an SDK
  catalog.py          # products + prices (price book), region router
  intents.py          # payment intents, state machine, quarantine
  ledger.py           # append-only entries, derived balances
  events.py           # inbox insert, worker, handlers per event type, replay
  entitlements.py     # grant / extend / grace / revoke → projects onto `subscriptions`
  refunds.py          # refund saga, maker-checker, remedy ladder
  dunning.py          # grace clock, reminders, manual charge of outstanding invoices
  disputes.py
  reconcile.py        # sweepers, gap backfill, daily reconcile, settlement matcher
  notify.py           # outbox → email / in-app / WhatsApp templates, dedupe key
app/api/v1/endpoints/payments.py   # checkout sessions, status, webhooks, admin refunds/replay
```

`endpoints/subscriptions.py` keeps `/me`, `/plans`, `/config`. Its checkout, verify, sync and webhook routes become thin wrappers over the new core (kept for the frontend until it moves to `/payments`), then are removed.

### 4.2 Tables (migration `032_payments_core.sql`, additive)

| Table | Purpose | Key constraints |
|---|---|---|
| `products` | Sellable things: `kind` = `subscription` \| `one_time`, `plan_id` (for subscriptions), `entitlement` jsonb (what a purchase grants) | |
| `prices` | Price book: product × provider × currency, `amount_minor`, `interval`, `provider_price_id` (Stripe price / Razorpay plan) | unique (product, provider, currency, interval) where active |
| `payment_intents` | Our checkout: uid, product, price, provider, money, `state`, `idempotency_key`, `expires_at`, provider order/session/subscription id | unique (uid, idempotency_key); one open intent per (uid, product) |
| `provider_payments` | Every provider payment/charge seen: status, amount, fee, tax, `base_amount`/`base_currency`, error code/reason/step | unique (provider, provider_payment_id) |
| `payment_events` | Inbox: provider, `event_id`, type, aggregate id, encrypted raw payload, status (`pending`/`done`/`dead`), attempts, next attempt, error | unique (provider, event_id) |
| `payment_outbox` | Messages and domain events to send, dedupe key (`event_id`, channel, template) | unique dedupe key |
| `ledger_entries` | Append-only: type (`charge`, `fee`, `tax`, `refund`, `dispute_loss`, `settlement`, `fx_adjustment`), money, base money, intent, provider event | no UPDATE/DELETE (trigger) |
| `refunds` | Refund requests and their provider state, reason code, requested/approved by | unique our `refund_request_id` |
| `disputes` | Case, provider status, `respond_by`, evidence | |
| `entitlements` | Grant per purchase: uid, kind (`plan`, `credits`, `course`), period, `grace_until`, status, source intent | |
| `reconciliation_runs`, `settlements` | Run results, unmatched items queue | |

`subscriptions` stays the row the rest of the app reads. It gains `grace_until` and `provider_status`, and `get_user_plan` / `_ME_QUERY` count `status = 'past_due' AND grace_until > now()` as active. `entitlements.py` is the **only** writer of `subscriptions` once Phase 1 lands; `upsert_subscription_from_stripe` is retired.

### 4.3 State machine

As blueprint §4: `INITIATED → ATTEMPTING → AUTHORIZED → PAID`, side states `ATTEMPT_FAILED` (intent stays open), `EXPIRED` (our 30-min TTL; a late capture is still honoured), `QUARANTINED` (any amount/currency/order mismatch: grants nothing, alerts). Refunds and disputes are sub-ledgers on a `PAID` intent. Ranks only move forward; an event that would move backwards or contradicts our state triggers a fetch from the provider and we project from that.

Stripe maps on the same states: Checkout Session `open` → ATTEMPTING, `complete` + `paid` → PAID, `expired` → EXPIRED; `invoice.paid` → renewal; `invoice.payment_failed` → PAST_DUE.

### 4.4 Checkout flow

1. `POST /payments/checkout-sessions` `{product_id, idempotency_key}` (auth: `get_unlocked_account_holder` + D7 adult check). Server picks provider and currency from the region router (`cf-ipcountry`, then the parent's saved billing country) and the price from `prices`. No client amount, no client plan id.
2. Insert intent (`INITIATED`), create the provider object: Razorpay order (`receipt` = intent id, `notes` = intent id, uid, product, env; no learner data) or subscription; Stripe Checkout Session (`client_reference_id` = uid, metadata = intent id).
3. Return what the client needs to open checkout (Razorpay key id + order/subscription id, or the Stripe URL).
4. Razorpay handler → `POST /payments/checkout-sessions/{id}/confirm` with the three ids + signature. Server checks the signature against **the order id stored on the intent**, then fetches the payment: `captured` → PAID and grant; `authorized` → the client polls `GET /payments/checkout-sessions/{id}` with backoff for about 60 s. Stripe's success redirect calls the same confirm route, which fetches the session.
5. The success page renders from `GET /payments/checkout-sessions/{id}`, never from query parameters.

### 4.5 Webhook ingress

`async def` route: read raw bytes → verify signature with current then previous secret (bad → 401 + security log) → `run_in_threadpool(insert payment_events ON CONFLICT DO NOTHING)` → 200. No JSON business logic in the request. Business errors never return 4xx/5xx; the worker deals with them.

### 4.6 Event catalogue

Blueprint §7 as written for Razorpay, with Stripe equivalents:

| Purpose | Razorpay | Stripe |
|---|---|---|
| One-time paid | `order.paid`, `payment.captured` | `checkout.session.completed` (paid), `payment_intent.succeeded` |
| Attempt failed | `payment.failed` | `payment_intent.payment_failed`, `checkout.session.expired` |
| Subscription started / renewed | `subscription.authenticated`, `.activated`, `.charged` | `customer.subscription.created`, `invoice.paid` |
| Renewal failed / halted | `subscription.pending`, `.halted` | `invoice.payment_failed`, `customer.subscription.updated` (`past_due`, `unpaid`) |
| Cancel / pause / complete | `subscription.cancelled`, `.paused`, `.resumed`, `.completed`, `.updated` | `customer.subscription.updated` / `.deleted` |
| Refund | `refund.created`, `.processed`, `.failed`, `.speed_changed` | `charge.refunded`, `refund.updated`, `refund.failed` |
| Dispute | `payment.dispute.*` | `charge.dispute.*` |
| Settlement | `settlement.processed` | `payout.paid` / balance transactions |
| Method health | `payment.downtime.*` | — (own failure-rate monitor) |

---

## 5. Scenario coverage (S1–S24)

All apply as written except:

- **S10 international card on Razorpay, S22 FX at settlement:** Razorpay only takes INR from India, so S10 becomes "Indian card blocked for international use" handling and S22 applies to Stripe multi-currency (if Phase 4 adds non-USD prices).
- **S13 endpoint disabled after 24 h:** Railway downtime of that length is the trigger; the gap job covers both providers (Stripe retries for 3 days).
- **S23 key mix-up:** startup assertion in `main.py` lifespan: production requires `rzp_live_` / `sk_live_` / `pk_live_`, every other environment requires the test prefixes. Refuse to start on a mismatch.
- **S24 child as payer:** D7. Profiles can never pay already (`get_unlocked_account_holder` rejects `X-Profile-Id`); the new check is about teen logins.

Each phase's exit criteria name the S-numbers whose tests must pass.

---

## 6. Phases

| Phase | Scope | Exit criteria |
|---|---|---|
| **H Hotfix** | Section 1 items 1–2 (server-side plan id, fetch on subscription verify), item 6, bad-signature 401 | Unit tests; pay on dev with a tampered `plan_id` and get the paid plan only |
| **P0 Foundations** | D2/D4/D7 answered. Migration 032. `money.py`, `ports.py`, both adapters wrapping today's calls, the import-lint test, key-prefix assertion, dual webhook secrets. Local `payments_db` test harness (disposable Postgres, like `schools_db`) | Test-mode round trip on dev for both providers through the adapters; lint test green |
| **P1 Core payments** | Intents, checkout sessions with idempotency, confirm + status endpoints, inbox + worker + dead-letter + replay, state machine, ledger, quarantine, entitlement projection onto `subscriptions`, receipts. Both providers' webhooks move onto the inbox. Old routes become wrappers | S1–S5, S11, S12, S23, S24 pass; Playwright E2E: pay on dev with Razorpay test mode and with Stripe test mode, close the tab before the handler, still get access |
| **P2 Failures and refunds** | Failed-payment classification and UX, late auth, auto-refund detection, refund service, maker-checker admin refunds, remedy ladder, failure and refund messages | S6–S9, S16–S19 pass |
| **P3 Subscriptions and dunning** | Grace (`grace_until`), dunning reminders, card-change links (Razorpay `subscription_card_change`, Stripe billing portal), manual charge of outstanding Razorpay invoices, completion → renewal offer; fixes section 1 items 4–5 | S20 pass; dunning recovery rate on the health view |
| **P4 One-time products and price book** | `products`/`prices` populated (D5b), admin Plans tab manages prices, region router, one-time entitlements (pass / credits / course) | Buy each one-time product on dev with both providers |
| **P5 Disputes and finance** | Dispute cases + evidence pack, daily reconcile, settlement matcher, finance CSV export, tax hook (D6) | Zero unexplained variance on dev for 2 weeks of test traffic |
| **P6 Hardening and go-live** | Chaos harness (replay, duplicate, reorder, drop, delay, bad signature, rotated secret, tampered amount, double refund, 25 h outage), load test of the webhook route at 10× peak, runbooks per scenario, rollout flag `PAYMENTS_V2_ROLLOUT_PCT` (uid hash) at 1% → 10% → 100% | Go-live checklist (blueprint §18) with the AWS items swapped for section 3 |

Flags: `PAYMENTS_V2_ENABLED` (default off) gates the new checkout; webhooks for both old and new flows land in the inbox from P1 so there is one source of truth during the rollout.

---

## 7. Epics → files

| Epic | Lands in |
|---|---|
| E1 pay port + adapters + gate | `payments/ports.py`, `payments/adapters/*`, `tests/unit/test_payments_import_gate.py` |
| E2 core, ledger, money, quarantine | `payments/money.py`, `intents.py`, `ledger.py`, migration 032 |
| E3 ingress, inbox, ordered worker, DLQ, replay | `payments/events.py`, `endpoints/payments.py`, `core/leader.py` start-up hook |
| E4 checkout + status | `endpoints/payments.py`, `payments/catalog.py` |
| E5 entitlements | `payments/entitlements.py`, `subscription_service.get_user_plan` grace clause |
| E6 notifications | `payments/notify.py`, email templates in `ai_provider_config`/notification templates |
| E7 refunds | `payments/refunds.py`, admin endpoints + Admin UI tab |
| E8 dunning | `payments/dunning.py`, scheduler jobs |
| E9 disputes | `payments/disputes.py` |
| E10 reconciliation | `payments/reconcile.py`, scheduler jobs, finance export |
| E11 observability | `payments.*` logs, Sentry tags, admin health view, Brevo alerts |
| E12 chaos + contract tests | `tests/payments/` (unit + `payments_db`), recorded provider payload fixtures |

Frontend work is in [frontend-changes.md](frontend-changes.md).

---

## 8. Things in the blueprint that don't apply

- AWS services (Lambda, API Gateway, SQS, Secrets Manager), Dynatrace/Geneos: replaced per section 3.
- "The three sacred wrappers" and the ESLint gate: ECALT has no such wrappers; the gate becomes a pytest import check.
- "The 40% AI-spend cap computed on net revenue": there is no such cap in ECALT today. The ledger's net-revenue view can feed the admin Revenue tab and the EVE cost governor's `usd_inr_rate` valuation later if wanted.
- Razorpay international cards, multi-currency presentment, ACH, EEFC (§12): Stripe covers non-India customers (D1).
- YouPI-PG references: the patterns are adopted, the project itself is not a dependency.

## 9. VERIFY before build

- The Razorpay account's enabled events (disputes, `order.paid`, `payment.downtime.*`, settlements) on the Dashboard.
- Razorpay subscription failure emails: decide whether ECALT or Razorpay sends each message (one sender per type).
- Stripe: Customer Portal configuration for card change and cancel; Smart Retries schedule (it replaces the blueprint's T+1..T+3 for Stripe).
- Refund wording: promise 5–10 business days.
- Policy pages (Terms, Privacy, Refund and Cancellation) exist and match D4 before live keys.

## 10. Tax (D6): what to settle with a chartered accountant

Not tax advice. These are the questions the build depends on.

- **Which entity sells, and where is the Stripe account?** Everything below changes if the seller is not an Indian company.
- **India (Razorpay):** online education that isn't a recognised degree or school curriculum is normally taxed under GST at 18%. GST registration is required above the services turnover threshold (₹20 lakh in most states). Questions: are we registered; do we show prices GST-inclusive (recommended for consumers); who issues the GST invoice (Razorpay Invoices or our own generator from the ledger); which SAC code.
- **Selling abroad from India (Stripe):** usually an export of services, zero-rated under a Letter of Undertaking when paid in foreign currency. Questions: is an LUT filed; how is FIRC / purpose-code evidence kept.
- **Foreign consumer taxes on digital services:** the EU and UK charge VAT on e-services to consumers from the first sale for sellers outside them; Australia, Singapore and others have thresholds; US states have their own economic-nexus thresholds. Stripe Tax can calculate and track these. Question: from which markets and volumes do we register.
- **What we build regardless:** tax as a separate `ledger_entries` line, the tax amount and rate on every receipt, prices stored tax-inclusive per currency, and a hook where a tax calculator (Stripe Tax for Stripe; a GST rule for India) plugs in.
