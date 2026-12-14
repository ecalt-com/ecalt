-- GST tax invoices and credit notes (plans/global-payments/tax.md).
-- ECALT is a GST-registered Indian supplier. Every captured payment gets one
-- tax invoice; every refund gets one credit note against that invoice.
--
-- Additive and idempotent. Safe before the code deploys: nothing reads these
-- tables until GST_ENABLED=true.
--
-- Retention: GST law requires these records for about 6 years (72 months from
-- the annual return due date), so account deletion does NOT delete them and
-- there is no foreign key to users.
--
-- Rollback: DROP TABLE public.tax_documents; DROP TABLE public.tax_document_series;

-- 1. Gapless numbering per series and financial year. A number is taken with
--    UPDATE ... RETURNING inside the same transaction as the document insert,
--    so a rolled-back insert also gives the number back.
CREATE TABLE IF NOT EXISTS public.tax_document_series (
    series     text    NOT NULL,          -- 'invoice' | 'credit_note'
    fy         text    NOT NULL,          -- '2026-27' (April to March, IST)
    next_no    integer NOT NULL DEFAULT 1,
    PRIMARY KEY (series, fy)
);

-- 2. Invoices and credit notes. Amounts are integer minor units of `currency`.
CREATE TABLE IF NOT EXISTS public.tax_documents (
    id                    uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    doc_type              text        NOT NULL CHECK (doc_type IN ('invoice', 'credit_note')),
    number                text        NOT NULL UNIQUE,
    fy                    text        NOT NULL,
    issued_at             timestamptz NOT NULL DEFAULT now(),
    supplied_at           timestamptz NOT NULL,           -- payment / refund time

    uid                   text,                           -- buyer account (no FK: retention)
    buyer_name            text,
    buyer_email           text,
    buyer_country         text,                           -- ISO-3166 alpha-2
    buyer_state_code      text,                           -- GST state code for Indian buyers
    buyer_gstin           text,

    provider              text        NOT NULL CHECK (provider IN ('razorpay', 'stripe')),
    provider_payment_id   text        NOT NULL,           -- Razorpay pay_…, Stripe in_…
    provider_charge_id    text,                           -- Stripe ch_… (refund lookup)
    provider_refund_id    text,                           -- credit notes only
    original_document_id  uuid        REFERENCES public.tax_documents(id),

    description           text        NOT NULL,
    sac                   text        NOT NULL,
    currency              text        NOT NULL,
    gross_minor           bigint      NOT NULL CHECK (gross_minor >= 0),
    taxable_minor         bigint      NOT NULL CHECK (taxable_minor >= 0),
    cgst_minor            bigint      NOT NULL DEFAULT 0,
    sgst_minor            bigint      NOT NULL DEFAULT 0,  -- SGST or UTGST
    igst_minor            bigint      NOT NULL DEFAULT 0,
    tax_rate_bp           integer     NOT NULL,            -- 1800 = 18%
    supply_type           text        NOT NULL CHECK (supply_type IN
                              ('intra_state', 'inter_state', 'export_lut', 'export_igst')),
    place_of_supply       text        NOT NULL,            -- state code, or country for exports

    fx_rate_inr           numeric(14, 6),                  -- foreign-currency documents
    inr_gross_paise       bigint,

    supplier              jsonb       NOT NULL,            -- GSTIN, name, address, LUT at issue
    evidence              jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at            timestamptz NOT NULL DEFAULT now(),

    CHECK (taxable_minor + cgst_minor + sgst_minor + igst_minor = gross_minor),
    CHECK ((doc_type = 'credit_note') = (original_document_id IS NOT NULL)),
    CHECK ((doc_type = 'credit_note') = (provider_refund_id IS NOT NULL))
);

-- One invoice per provider payment, one credit note per provider refund.
CREATE UNIQUE INDEX IF NOT EXISTS tax_documents_invoice_payment_uq
    ON public.tax_documents (provider, provider_payment_id) WHERE doc_type = 'invoice';
CREATE UNIQUE INDEX IF NOT EXISTS tax_documents_credit_refund_uq
    ON public.tax_documents (provider, provider_refund_id) WHERE doc_type = 'credit_note';
CREATE INDEX IF NOT EXISTS tax_documents_uid_idx ON public.tax_documents (uid, issued_at DESC);
CREATE INDEX IF NOT EXISTS tax_documents_supplied_idx ON public.tax_documents (supplied_at);
CREATE INDEX IF NOT EXISTS tax_documents_charge_idx
    ON public.tax_documents (provider, provider_charge_id) WHERE provider_charge_id IS NOT NULL;

-- Issued documents are never deleted.
CREATE OR REPLACE FUNCTION public.tax_documents_no_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tax_documents rows cannot be deleted (GST record retention)';
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'tax_documents_no_delete_trg') THEN
        CREATE TRIGGER tax_documents_no_delete_trg
            BEFORE DELETE ON public.tax_documents
            FOR EACH ROW EXECUTE FUNCTION public.tax_documents_no_delete();
    END IF;
END $$;

ALTER TABLE public.tax_document_series ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tax_documents ENABLE ROW LEVEL SECURITY;
