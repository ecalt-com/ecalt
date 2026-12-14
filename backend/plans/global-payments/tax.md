# GST Tax Invoicing (D6)

**Basis:** ECALT is a company registered in India (decided 2026-12-13). It sells online learning to consumers in India through Razorpay (INR) and to consumers abroad through Stripe (USD).
**Status (2026-12-14):** built on `feature/dev` behind `GST_ENABLED` (default off). Migration `033_tax_invoices.sql` applied to the **dev** DB only. Railway **dev** has `GST_ENABLED=true` with a synthetic GSTIN `29ZZZZZ0000Z1ZM` ("ECALT DEV TEST"); verified there: a real Razorpay test-mode payment (₹799) → `INV/26-27/000001` (677.12 + CGST 60.94 + SGST 60.94), PDF, register/B2C CSVs, idempotent backfill. Frontend built the same day: Profile **Invoices** card, Admin **Tax (GST)** tab, "incl. GST" on INR prices (only when `/subscriptions/config` says `gst_enabled`); `e2e/gst-invoices.authed.spec.ts` passes 3× in a row on dev. Not on prod.
**Not tax advice.** Every line marked **VERIFY** needs the chartered accountant's sign-off before `GST_ENABLED` goes on in production.

## Rules implemented

| Case | Treatment | Code |
|---|---|---|
| Rate | 18% (`GST_RATE_BP=1800`). Online education outside a recognised degree/school curriculum is taxable. **VERIFY** | `gst.compute` |
| Price | **Tax-inclusive.** The amount the customer paid is the invoice total; tax is taken out of it (`taxable = round(gross × 100/118)`) | `gst.split_inclusive` |
| India, buyer state unknown | Place of supply = supplier's state (IGST Act s.12(2)(b)(ii): no address on record). CGST 9% + SGST 9% (UTGST in a UT without a legislature) | `gst.classify` |
| India, buyer state on record and different | IGST 18%. Nothing collects the state yet (frontend-changes.md) | `gst.classify` |
| Paid in INR by a foreign card | Domestic: export needs payment in convertible foreign exchange | `gst.classify` |
| Paid in USD, every location signal outside India (Stripe billing country, card country) | Export of services. With `GST_LUT_ARN`: zero-rated, "supply meant for export under LUT without payment of integrated tax". Without: IGST 18% charged (claim refund later) | `gst.classify` |
| Paid in USD, any Indian signal or no signal | Domestic (conservative: GST charged) | `gst.classify` |
| Refund | Credit note against the original invoice, same supply type and rate, capped at the invoice amount minus earlier credit notes | `issue_credit_note` |
| SAC | `999293` by default (`GST_SAC_CODE`). **VERIFY**: education (9992) vs OIDAR (9984) classification | config |
| Foreign consumption taxes (EU/UK VAT etc.) | **Not handled.** Indian supplier selling e-services to EU/UK consumers owes their VAT from the first sale. **VERIFY** which markets to register in; Stripe Tax can then be switched on for Stripe | — |

## Invoices

- **One tax invoice per captured payment** (each Razorpay payment, each paid Stripe invoice, including renewals), **one credit note per refund**. Idempotent on the provider id; a second call returns the same document.
- **Numbering:** `INV/26-27/000001`, `CN/26-27/000001`. Consecutive with no gaps, restarting each financial year (April–March, IST), max 16 characters (CGST Rule 46(b)). The counter row is updated in the same transaction as the insert, so a rollback returns the number.
- **Particulars (Rule 46 / 53):** supplier legal and trade name, address, GSTIN, state; number and date; buyer name/email/country (name and address are not mandatory for B2C under ₹50,000); place of supply with state name; SAC; taxable value; CGST/SGST/IGST rate and amount; total; reverse charge "No"; LUT wording on exports; INR value and rate on foreign-currency invoices; "Authorised signatory". **VERIFY** whether a digital signature is needed on the PDF.
- **Supplier snapshot:** GSTIN, name, address and LUT are stored on each document, so later config changes don't alter issued invoices.
- **Retention:** rows can't be deleted (trigger). Account deletion leaves them (GST requires ~6 years). **VERIFY** with the DPDP position: we keep name/email on invoices.
- **Foreign-currency value:** for Stripe, the INR amount and rate come from the charge's balance transaction (Stripe India settles in INR). **VERIFY** the CA accepts this rate (Rule 34 says RBI reference rate); otherwise reports need re-valuing.
- **E-invoicing (IRN) and B2C dynamic QR:** not built. Needed only above ₹5 crore (B2B IRN) / ₹500 crore (B2C QR) turnover.

## Where invoices get issued

| Trigger | Hook |
|---|---|
| `/subscriptions/razorpay/verify` succeeds | `on_razorpay_payment` (uses the payment already fetched) |
| Razorpay webhook `payment.captured`, `subscription.charged`, `order.paid` | `on_razorpay_payment_event` (finds the buyer via payment, order or subscription notes) |
| Razorpay webhook `refund.processed` | `on_razorpay_refund` |
| Stripe webhook `invoice.paid` | `on_stripe_invoice_paid` (charge lookup works on old and new Stripe API versions) |
| Stripe webhook `charge.refunded` | `on_stripe_charge_refunded` → each refund |
| Daily 03:10 (prod scheduler) and `POST /admin/tax/backfill?days=` | `backfill`: lists the providers' payments and refunds for the window and issues anything missing |

Hooks never raise: a tax failure can't break a payment. **Webhook events to enable:** Razorpay `refund.processed` (+ `order.paid` optional); Stripe `invoice.paid`, `charge.refunded`.

## Endpoints

| Route | Who | |
|---|---|---|
| `GET /invoices` | account holder | Own invoices and credit notes; `{"enabled": false}` while off |
| `GET /invoices/{id}/pdf` | account holder | 404 unless it's theirs |
| `GET /admin/tax/documents?month=YYYY-MM` | admin | |
| `GET /admin/tax/documents/{id}/pdf` | admin | |
| `GET /admin/tax/reports/{register\|b2cs\|exports}?month=YYYY-MM` | admin | CSVs for the CA: full register; GSTR-1 B2C-small (by place of supply and rate, net of credit notes); GSTR-1 table 6A exports (WOPAY/WPAY) |
| `POST /admin/tax/backfill?days=` | admin | 1–31 days |

## Settings

`GST_ENABLED`, `GST_GSTIN` (validated incl. checksum; invalid keeps GST off and logs `gst.misconfigured`), `GST_LEGAL_NAME`, `GST_TRADE_NAME`, `GST_ADDRESS`, `GST_LUT_ARN`, `GST_SAC_CODE`, `GST_RATE_BP`, `GST_EFFECTIVE_FROM` (registration date; no invoices for earlier payments), `GST_INVOICE_PREFIX`, `GST_CREDIT_NOTE_PREFIX`.

## Go-live checklist

1. CA signs off the VERIFY items above, the SAC code and the INR conversion rate.
2. LUT filed for the financial year → `GST_LUT_ARN` (renew every April).
3. Apply migration 033 to prod (`run_migrations.py --file`).
4. Set the GST env vars on Railway production, `GST_EFFECTIVE_FROM` = registration date.
5. Enable the webhook events above on Razorpay live and Stripe live.
6. `POST /admin/tax/backfill?days=31` once, check the register CSV with the CA.
7. Decide prices: today's INR prices become GST-inclusive, so net revenue drops by 15.25% (1/1.18) unless prices go up. Pricing copy says "incl. GST".
8. Terms/Refund policy mention GST invoices and credit notes.
