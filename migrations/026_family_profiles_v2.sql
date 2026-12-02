-- Family profiles v2 (plans/family-profiles/netflix-profiles-v2.md). Additive and
-- idempotent; safe to apply before the code deploys.

-- G1: the sign-up intent answer ("learning for myself" / "I'm a parent"), asked once.
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS signup_intent text;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_signup_intent_check') THEN
    ALTER TABLE public.users
      ADD CONSTRAINT users_signup_intent_check CHECK (signup_intent IN ('self', 'parent'));
  END IF;
END $$;

-- G3: parent-approved features. Holds only the parent's explicit choices; a feature
-- that is missing here falls back to the age-based default in services/child_features.py.
ALTER TABLE public.child_settings
  ADD COLUMN IF NOT EXISTS features jsonb NOT NULL DEFAULT '{}'::jsonb;
