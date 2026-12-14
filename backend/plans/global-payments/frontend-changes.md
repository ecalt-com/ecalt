# Global Payments — Frontend Changes

Backend plan: [README.md](README.md). Frontend lives in `../../frontend` (Vite/React on Vercel). Nothing here is built yet.

## Hotfix (phase H)
- No change needed. `Pricing.tsx` keeps sending `plan_id` to `/subscriptions/razorpay/verify`; the server stops trusting it.
- Add `prefill.contact` (parent phone in `+91…` format) to Razorpay options when we have it.

## Phase 1: checkout sessions
- `Pricing.tsx`: replace `POST /subscriptions/checkout` with `POST /payments/checkout-sessions` `{product_id, idempotency_key}`. Generate the key once per click (`crypto.randomUUID()`) and reuse it on retries of the same click.
- Razorpay handler: post the three ids + signature to `POST /payments/checkout-sessions/{id}/confirm`, then navigate to `/welcome?session={id}`.
- Stripe: `success_url` becomes `/welcome?session={id}`; `Welcome.tsx` calls the same confirm route instead of `/subscriptions/sync`.
- `Welcome.tsx`: render only from `GET /payments/checkout-sessions/{id}`. States: `paid` → welcome; `confirming` → "Confirming your payment…" and poll with backoff (1, 2, 4, 8 … s, about 60 s total); `failed` → retry and change-method buttons; `quarantined` → "We're checking this payment; you won't be charged twice", support link.
- Client `payment.failed` handler: telemetry only (send code/reason/step to the backend log endpoint); no state change.
- Replace the `alert()` calls with inline messages.

## Phase 2: failures and refunds
- Failure messages by class (decline, 3DS abandoned, bank timeout, insufficient funds): suggest another method; "if money was debited it returns in 5–7 working days" with the payment reference.
- Account page: **My purchases** list (intents, status, receipts, refund status with ETA and bank reference once present).
- Admin: **Refunds** tab (request with reason code, approve as a second admin above the threshold, remedy-ladder status), **Payments health** (DLQ, quarantined intents, failure rates, webhook lag) and event replay.

## Phase 3: subscriptions and dunning
- Banner when the plan is `past_due` with grace remaining: "Payment failed, update your card" with the card-change link (Razorpay hosted link or Stripe billing portal URL from the backend).
- Banner when halted / grace expired: "Access paused, fix payment to resume".
- Manage subscription: cancel, pause, resume (period-end semantics shown in the copy).

## Phase 4: one-time products
- Pricing shows one-time products from `GET /payments/catalog` (server picks currency by region).
- Admin Plans tab: manage `products` and `prices` per provider and currency.

## E2E (per phase, dark mode)
Playwright against the Vercel dev deployment + Railway dev with test keys: Razorpay test-mode success, failure and close-tab-before-handler; Stripe test card success, decline and 3DS. Record in dark mode.

## GST invoices: BUILT 2026-12-14 (`components/InvoicesCard.tsx` on Profile, `admin/tabs/TaxTab.tsx`, `lib/invoicesApi.ts`, `e2e/gst-invoices.authed.spec.ts` green on dev)
- Account / billing page: **Invoices** list from `GET /api/v1/invoices` (hide the section when `enabled` is false). Columns: number, date, description, total (`gross_minor` + `currency`), type (invoice / credit note). Download button → `GET /api/v1/invoices/{id}/pdf` (send the auth header; save the blob as the filename from `Content-Disposition`).
- Pricing page (India): show "incl. GST" under INR prices.
- Optional later: ask Indian parents for their state at checkout (saves a correct place of supply for inter-state IGST); send it to the backend for `Evidence.state_code`.
- Admin: **Tax** tab: month picker, documents table with PDF links, three CSV download buttons (`/admin/tax/reports/register|b2cs|exports?month=`), and a "Backfill last N days" button (`POST /admin/tax/backfill?days=`).


## Razorpay for everyone (D1b): BUILT 2026-12-14

- `PaymentConfig.paymentGateway` from `/subscriptions/config` `payment_gateway` (`auto` | `razorpay`).
- Pricing: footer says "Powered by Razorpay" for USD when `razorpay`; checkout already follows the backend's `gateway` and `currency`.
- Card check: `lib/cardCheck.ts` `runCardCheck(childUid, getToken, email)` → `'verified' | 'redirected' | 'cancelled'`. Razorpay opens Checkout with the order from `/verify/card` and posts `{razorpay_order_id, razorpay_payment_id, razorpay_signature}` to `/verify/card/confirm`; Stripe keeps the redirect + `verify_session` return leg. Used by `AddChildWizard` (shows "Card verified" in place) and `Family`.
- Copy: "nothing is charged" now depends on the gateway (wizard, family dashboard); Parents and Privacy Policy say "at most ₹1 or $1, refunded straight away".
