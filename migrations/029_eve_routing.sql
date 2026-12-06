-- EVE Phase 3: routing upgrade (backend/plans/eve-visual-engine).
-- Additive and idempotent; safe before the code deploys. The code reads these
-- only while EVE_ROUTING_ENABLED / EVE_OWN_ASSET_SEARCH_ENABLED are on.

-- Brief dedup: every VLO made through the router carries its briefId.
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS brief_id text;
CREATE INDEX IF NOT EXISTS idx_vlo_brief_id ON visual_learning_objects (brief_id) WHERE brief_id IS NOT NULL;

-- In-flight claims: one producer per brief at a time (thundering herd).
CREATE TABLE IF NOT EXISTS eve_brief_claims (
    brief_id      text PRIMARY KEY,
    claimed_until timestamptz NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE eve_brief_claims ENABLE ROW LEVEL SECURITY;

-- Learner T2 (image generation) allowance per paying account per day.
CREATE TABLE IF NOT EXISTS eve_learner_quota (
    uid      text NOT NULL,
    day      date NOT NULL,
    t2_count integer NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, day)
);
ALTER TABLE eve_learner_quota ENABLE ROW LEVEL SECURITY;

INSERT INTO eve_budget_config (key, value, description) VALUES
    ('router_min_fit',           0.5,  'Strategies with a capability fit (0-1) below this are left off the ladder'),
    ('own_asset_min_similarity', 0.6,  'Own images at least this similar (cosine, 0-1) are checked by the vision gate for reuse'),
    ('learner_t2_daily_free',    0,    'Image generations per day a free learner may trigger'),
    ('learner_t2_daily_paid',    5,    'Image generations per day a paying account may trigger')
ON CONFLICT (key) DO NOTHING;

-- Own-asset similarity search (pgvector). Skipped where the extension is not
-- available; EVE_OWN_ASSET_SEARCH_ENABLED must then stay off.
DO $$
DECLARE
    ext_schema text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
        RAISE NOTICE 'pgvector not available: own-asset search columns skipped';
        RETURN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
            CREATE EXTENSION vector WITH SCHEMA extensions;
        ELSE
            CREATE EXTENSION vector;
        END IF;
    END IF;
    SELECT extnamespace::regnamespace::text INTO ext_schema FROM pg_extension WHERE extname = 'vector';
    EXECUTE format(
        'ALTER TABLE public.visual_learning_objects ADD COLUMN IF NOT EXISTS brief_embedding %I.vector(512)',
        ext_schema);
    EXECUTE format(
        'CREATE INDEX IF NOT EXISTS idx_vlo_brief_embedding ON public.visual_learning_objects '
        'USING hnsw (brief_embedding %I.vector_cosine_ops) WHERE brief_embedding IS NOT NULL',
        ext_schema);
END
$$;
