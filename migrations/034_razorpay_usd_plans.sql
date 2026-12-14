-- 034: Razorpay for every customer (plans/global-payments/README.md, decision D1b).
-- Customers outside India pay in USD through Razorpay, which needs a second
-- Razorpay plan per tier (Razorpay plans have one currency each).
-- Additive and idempotent: safe to apply before the code deploys.

ALTER TABLE plan_configs ADD COLUMN IF NOT EXISTS razorpay_plan_id_usd text;
