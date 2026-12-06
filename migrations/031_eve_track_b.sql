-- EVE Phase 6: Track B (reach content) MVP (backend/plans/eve-visual-engine).
-- Additive and idempotent; safe before the code deploys. Nothing reads these
-- while EVE_TRACK_B_ENABLED is off, and nothing is ever posted outside
-- production or while EVE_TRACK_B_DRY_RUN is on (the default).

-- Raw items from the source adapters, one row per source item.
CREATE TABLE IF NOT EXISTS trend_items (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source       text NOT NULL,          -- wikipedia_top | nasa_rss | esa_rss | youtube_trending | calendar
    external_id  text NOT NULL,          -- stable id at the source (page title, guid, video id, calendar key)
    title        text NOT NULL,
    summary      text,
    url          text,
    metric       double precision NOT NULL DEFAULT 0,  -- views, rank-derived score, ...
    published_at timestamptz,
    fetched_at   timestamptz NOT NULL DEFAULT now(),
    cluster_key  text,
    score        double precision,
    score_detail jsonb,
    status       text NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new', 'dropped', 'scored', 'selected', 'used')),
    drop_reason  text,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_trend_items_fetched ON trend_items (fetched_at DESC);
CREATE INDEX IF NOT EXISTS idx_trend_items_status ON trend_items (status, score DESC);
ALTER TABLE trend_items ENABLE ROW LEVEL SECURITY;

-- What each platform accepts (character limits, links, hashtags, image).
CREATE TABLE IF NOT EXISTS platform_specs (
    platform       text PRIMARY KEY,
    max_chars      integer NOT NULL,
    max_hashtags   integer NOT NULL DEFAULT 3,
    allows_links   boolean NOT NULL DEFAULT true,
    image_aspect   text NOT NULL DEFAULT '1.91:1',
    ai_label       text NOT NULL DEFAULT 'Made with AI assistance',
    enabled        boolean NOT NULL DEFAULT true,
    updated_at     timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE platform_specs ENABLE ROW LEVEL SECURITY;
INSERT INTO platform_specs (platform, max_chars, max_hashtags, allows_links, image_aspect) VALUES
    ('telegram', 1024, 3, true, '16:9'),   -- photo caption limit; text-only posts allow 4096
    ('linkedin', 3000, 3, true, '1.91:1'),
    ('facebook', 2000, 3, true, '1.91:1')
ON CONFLICT (platform) DO NOTHING;

-- A pack: one trend turned into a brief, platform variants and a visual,
-- waiting for human approval. Never published without approval; expires.
CREATE TABLE IF NOT EXISTS content_packs (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trend_item_id  uuid REFERENCES trend_items(id) ON DELETE SET NULL,
    cluster_key    text,
    status         text NOT NULL DEFAULT 'pending_approval'
                   CHECK (status IN ('pending_approval', 'approved', 'rejected', 'expired',
                                     'publishing', 'published', 'partial', 'failed')),
    sensitivity    text NOT NULL DEFAULT 'low' CHECK (sensitivity IN ('low', 'medium')),
    approvals_needed integer NOT NULL DEFAULT 1,
    brief          jsonb NOT NULL,
    variants       jsonb NOT NULL,       -- {platform: {text, hashtags, link, ...}}
    visual         jsonb,                -- {url, attribution, license, qa_verdict} or null (text post)
    deep_link      text,
    journey_id     text,
    cost_cents     numeric(12, 4) NOT NULL DEFAULT 0,
    dry_run        boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL,
    scheduled_for  timestamptz,
    decided_at     timestamptz
);
CREATE INDEX IF NOT EXISTS idx_content_packs_status ON content_packs (status, created_at DESC);
ALTER TABLE content_packs ENABLE ROW LEVEL SECURITY;

-- Every human decision. Two distinct approvers for medium sensitivity.
CREATE TABLE IF NOT EXISTS pack_approvals (
    id         bigserial PRIMARY KEY,
    pack_id    uuid NOT NULL REFERENCES content_packs(id) ON DELETE CASCADE,
    approver   text NOT NULL,
    decision   text NOT NULL CHECK (decision IN ('approved', 'rejected')),
    platforms  text[],
    note       text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (pack_id, approver)
);
ALTER TABLE pack_approvals ENABLE ROW LEVEL SECURITY;

-- One row per pack + platform + variant: the idempotency key. Attempts and
-- the last error live here; status 'dead' is the dead-letter queue.
CREATE TABLE IF NOT EXISTS publish_receipts (
    id            bigserial PRIMARY KEY,
    pack_id       uuid NOT NULL REFERENCES content_packs(id) ON DELETE CASCADE,
    platform      text NOT NULL,
    variant       text NOT NULL DEFAULT 'a',
    status        text NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'posted', 'dry_run', 'failed', 'dead', 'skipped')),
    attempts      integer NOT NULL DEFAULT 0,
    external_id   text,
    external_url  text,
    last_error    text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (pack_id, platform, variant)
);
ALTER TABLE publish_receipts ENABLE ROW LEVEL SECURITY;

INSERT INTO eve_budget_config (key, value, description) VALUES
    ('track_b_packs_per_day',     2,   'Packs generated per day (1-3 recommended)'),
    ('track_b_pack_ttl_hours',    36,  'A pack not approved within this many hours expires (never published)'),
    ('track_b_min_score',         40,  'Trend score (0-100) a cluster needs to be considered'),
    ('track_b_topic_cooldown_days', 7, 'Days before a cluster or category may be used again'),
    ('track_b_max_attempts',      3,   'Publish attempts per platform before the receipt is dead-lettered')
ON CONFLICT (key) DO NOTHING;
