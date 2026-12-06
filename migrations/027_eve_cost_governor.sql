-- EVE (ECALT Visual Engine) Phase 1 — cost governor, kill switches, provenance.
-- Plan: backend/plans/eve-visual-engine/README.md (section 6.1, Phase 1).
-- Additive and idempotent: safe to apply before the code that uses it deploys.

-- Budget knobs. Every number the governor uses lives here so it can change
-- without a deploy (admin endpoint PUT /admin/eve/config/{key}).
CREATE TABLE IF NOT EXISTS eve_budget_config (
    key         text PRIMARY KEY,
    value       numeric NOT NULL,
    description text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

INSERT INTO eve_budget_config (key, value, description) VALUES
    ('pool_share_pct',        5,    'EVE monthly pool as % of estimated monthly revenue'),
    ('pool_floor_cents',      5000, 'Minimum EVE monthly pool in cents, used while revenue is small'),
    ('track_b_monthly_cents', 1500, 'Track B (Reach Content) monthly allowance in cents'),
    ('track_b_max_pool_pct',  30,   'Track B allowance never exceeds this % of the EVE pool'),
    ('t2_share_pct',          60,   'Generated stills (T2) share of the daily Track A cap'),
    ('burst_multiplier',      2,    'A day may spend up to this multiple of the average daily cap'),
    ('global_ai_alarm_pct',   40,   'Alarm and stop T2 when total AI spend exceeds this % of revenue'),
    ('usd_inr_rate',          85,   'INR per USD, for valuing Razorpay subscriptions')
ON CONFLICT (key) DO NOTHING;

-- Daily spend per track and tier. tier '*' is the track total and is the row
-- locked (SELECT ... FOR UPDATE) to serialise reservations for a track-day.
CREATE TABLE IF NOT EXISTS eve_spend_ledger (
    day          date NOT NULL,
    track        text NOT NULL CHECK (track IN ('A', 'B')),
    tier         text NOT NULL,
    spent_cents  numeric NOT NULL DEFAULT 0,
    calls        integer NOT NULL DEFAULT 0,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, track, tier)
);

-- Kill switches. Scopes: 'eve', 'track:A', 'track:B', 'tier:T2', 'provider:openai', ...
-- tripped = true means stop.
CREATE TABLE IF NOT EXISTS eve_kill_switches (
    scope       text PRIMARY KEY,
    tripped     boolean NOT NULL DEFAULT false,
    reason      text,
    updated_by  text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- One alert per scope, threshold and day.
CREATE TABLE IF NOT EXISTS eve_alerts_sent (
    day        date NOT NULL,
    scope      text NOT NULL,
    threshold  integer NOT NULL,
    sent_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, scope, threshold)
);

-- Provenance on every asset (blueprint section 4.8).
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS prompt_hash   text;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS model_version text;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS cost_cents    numeric;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS qa_verdict    text;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS expires_at    timestamptz;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS ai_generated  boolean NOT NULL DEFAULT false;
ALTER TABLE visual_assets ADD COLUMN IF NOT EXISTS track         text NOT NULL DEFAULT 'A';

ALTER TABLE eve_budget_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE eve_spend_ledger  ENABLE ROW LEVEL SECURITY;
ALTER TABLE eve_kill_switches ENABLE ROW LEVEL SECURITY;
ALTER TABLE eve_alerts_sent   ENABLE ROW LEVEL SECURITY;
