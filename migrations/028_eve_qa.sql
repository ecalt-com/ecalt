-- EVE (ECALT Visual Engine) Phase 2 — QA service.
-- Plan: backend/plans/eve-visual-engine/README.md, Phase 2.
-- Additive and idempotent. Needs 027 (eve_budget_config) first.

-- Verdict on the unit that is served (the VLO). NULL = created before QA
-- existed; served as before.
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS qa_verdict     text;
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS qa_checked_at  timestamptz;
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS qa_sampled_at  timestamptz;
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS qa_reviewed_at timestamptz;
ALTER TABLE visual_learning_objects ADD COLUMN IF NOT EXISTS qa_reviewer    text;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'vlo_qa_verdict_check') THEN
        ALTER TABLE visual_learning_objects ADD CONSTRAINT vlo_qa_verdict_check
            CHECK (qa_verdict IS NULL OR qa_verdict IN ('auto_approved', 'needs_review', 'approved', 'rejected'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_vlo_qa_verdict ON visual_learning_objects (qa_verdict)
    WHERE qa_verdict IN ('needs_review', 'rejected');

-- Every gate result, human decision and learner report.
CREATE TABLE IF NOT EXISTS visual_qa_events (
    id          bigserial PRIMARY KEY,
    vlo_id      uuid NOT NULL REFERENCES visual_learning_objects(id) ON DELETE CASCADE,
    stage       text NOT NULL CHECK (stage IN ('auto', 'human', 'report', 'sample')),
    gate        text,
    passed      boolean,
    hard        boolean,
    score       numeric,
    verdict     text,
    detail      jsonb NOT NULL DEFAULT '{}'::jsonb,
    actor       text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_visual_qa_events_vlo ON visual_qa_events (vlo_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_visual_qa_events_stage ON visual_qa_events (stage, created_at DESC);

ALTER TABLE visual_qa_events ENABLE ROW LEVEL SECURITY;

-- QA knobs live beside the budget knobs (same admin endpoint).
INSERT INTO eve_budget_config (key, value, description) VALUES
    ('qa_vision_min_score',     0.7, 'Vision-match alignment (0-1) below this sends the visual to review'),
    ('qa_minor_category_score', 0.2, 'For audiences that may include minors, any unsafe moderation score at or above this rejects'),
    ('qa_sample_pct',           2,   'Weekly share of auto-approved visuals sampled for human review')
ON CONFLICT (key) DO NOTHING;
