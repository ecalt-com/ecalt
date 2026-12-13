-- EVE blueprint G-01: consent state for profiles whose card step was skipped
-- while CARD_VERIFICATION_REQUIRED=false (testing), so they are restricted until
-- a parent verifies once verification is switched on at launch.
-- Additive and idempotent. Safe to apply before the code deploys: the old
-- backend reads none of the new columns, and the backfill below changes no
-- account_status, so no child loses access until the new code runs.
--
-- Rollback note: the new columns and index can be dropped
--   ALTER TABLE public.child_settings DROP COLUMN IF EXISTS verified_method,
--     DROP COLUMN IF EXISTS verifier, DROP COLUMN IF EXISTS verification_waived_at,
--     DROP COLUMN IF EXISTS restricted_at;
-- The backfill in step 3 moves mis-tiered profiles from 'email_plus' to 'card';
-- it records each moved uid in consent_events (action 'retiered'), so it can be
-- reversed with (the action CHECK constraint is a superset of 019's; leave it)
--   UPDATE child_settings SET verification_tier = 'email_plus', verification_waived_at = NULL
--    WHERE child_uid IN (SELECT uid FROM consent_events WHERE action = 'retiered'
--                          AND details->>'migration' = '032');

-- 1. Consent state per profile (blueprint 14.4): how and by whom it was verified,
--    whether the card step was waived (verification switched off) and when the
--    profile entered restricted mode.
ALTER TABLE public.child_settings
  ADD COLUMN IF NOT EXISTS verified_method text,
  ADD COLUMN IF NOT EXISTS verifier text,
  ADD COLUMN IF NOT EXISTS verification_waived_at timestamptz,
  ADD COLUMN IF NOT EXISTS restricted_at timestamptz;

CREATE INDEX IF NOT EXISTS child_settings_waived_unverified_idx
  ON public.child_settings (verification_waived_at)
  WHERE verification_waived_at IS NOT NULL AND verification_status <> 'verified';

-- 2. Fill verified_method / verifier for rows verified before this migration,
--    from the latest 'verified' consent event (or the email-plus follow-up).
UPDATE public.child_settings cs
   SET verified_method = ev.method,
       verifier = ev.parent_uid
  FROM (
    SELECT DISTINCT ON (uid) uid, method, parent_uid
      FROM public.consent_events
     WHERE action IN ('verified', 'followup_sent')
     ORDER BY uid, created_at DESC
  ) ev
 WHERE ev.uid = cs.child_uid
   AND cs.verification_status = 'verified'
   AND cs.verified_method IS NULL;

-- 3a. Audit actions for the guard: 'retiered' (moved to the card tier) and
--     'restricted' (entered restricted mode while unverified).
ALTER TABLE public.consent_events
    DROP CONSTRAINT IF EXISTS consent_events_action_check;
ALTER TABLE public.consent_events
    ADD CONSTRAINT consent_events_action_check CHECK (action = ANY (ARRAY[
        'requested'::text, 'granted'::text, 'refused'::text, 'revoked'::text,
        'reconsent'::text, 'age_up'::text, 'expired'::text, 'self_consent'::text,
        'followup_sent'::text, 'reported'::text, 'verified'::text, 'linked'::text,
        'retiered'::text, 'restricted'::text
    ]));

-- 3b. Re-tier profiles created while card verification was switched off.
--    Policy (app/core/jurisdiction.py) puts every under-13 and every minor in
--    India on the 'card' tier. A minor matching that rule but stored on
--    'email_plus' only got there because verification was off; the email-plus
--    follow-up may even have marked it 'verified'. Move it to 'card', unverified,
--    waived now. Once verification is switched on, the application restricts
--    it until a parent verifies. Nothing changes for anyone while it stays off.
--    Age uses the same conservative rule as age_from_birth().
WITH retier AS (
  SELECT cs.child_uid, u.jurisdiction
    FROM public.child_settings cs
    JOIN public.users u ON u.uid = cs.child_uid
   WHERE cs.verification_tier = 'email_plus'
     AND u.birth_year IS NOT NULL
     AND (
       (date_part('year', now())::int - u.birth_year
         - CASE WHEN u.birth_month IS NOT NULL
                     AND date_part('month', now())::int <= u.birth_month THEN 1 ELSE 0 END) < 13
       OR (upper(coalesce(u.jurisdiction, '')) = 'IN'
           AND (date_part('year', now())::int - u.birth_year
                 - CASE WHEN u.birth_month IS NOT NULL
                             AND date_part('month', now())::int <= u.birth_month THEN 1 ELSE 0 END) < 18)
     )
), moved AS (
  UPDATE public.child_settings cs
     SET verification_tier = 'card',
         verification_status = 'unverified',
         verified_at = NULL,
         verified_method = NULL,
         verifier = NULL,
         verification_waived_at = COALESCE(cs.verification_waived_at, now())
    FROM retier r
   WHERE cs.child_uid = r.child_uid
  RETURNING cs.child_uid, r.jurisdiction
)
INSERT INTO public.consent_events (uid, action, method, jurisdiction, details)
SELECT child_uid, 'retiered', 'migration', jurisdiction,
       jsonb_build_object('migration', '032', 'from_tier', 'email_plus', 'to_tier', 'card')
  FROM moved;
