# ADR 0001: Card verification stays off until launch (G-01)

- **Status:** accepted
- **Date:** 13 December 2026
- **Owner:** CTO (founder decision)
- **Blueprint:** sections 14.4 and 15.2 (G-01), decision D7

## Context

Production runs with `CARD_VERIFICATION_REQUIRED=false` for testing. Before this change, that flag downgraded every minor to the `email_plus` tier in `required_verification_tier`. The email-plus follow-up job then marked those profiles `verification_status = 'verified'`. Under-13s and Indian minors created during testing would therefore have stayed "verified" after the flag was switched on.

The blueprint asks for G-01 to make production refuse to start with verification off, unless a test allowlist is set. Its decision D7 recommends re-enabling verification now.

## Decision

The founder decided that **card verification stays off in production until launch** and is switched on at launch. Issue #43, the production checklist, tracks that. Therefore:

1. **No startup guard and no allowlist.** Production keeps running with the flag off, and behaves as it does today.
2. **The policy and the skip are separate.** `required_verification_tier` returns the policy alone: `card` for under-13s everywhere and for minors in India. `card_verification_waived()` is true while the flag is off. A profile whose card step is skipped keeps tier `card` and gets `child_settings.verification_waived_at`. It gets no email-plus follow-up, so it can never be marked verified without a real check.
3. **Testing mode looks the same as today.** While the flag is off, waived profiles are active, and nobody is asked to verify. `verification_required` is false in the create response and in the profile picker.
4. **Launch.** Once the flag is true, `assert_account_active` (behind `get_active_user`) blocks every waived, unverified profile. It returns 403 `consent_pending` with `reason: "verification_required"`, which existing clients already handle. The block holds until a parent verifies by card or holds a paid subscription. It covers every learner route, which is stricter than the blueprint's "AI features".
5. **Consent state.** `child_settings` gains `verified_method`, `verifier`, `verification_waived_at` and `restricted_at`. Every verification path records the method and the verifier.
6. **Back-fill (migration 032).** Any minor that policy puts on the card tier but is stored as `email_plus` is moved to `card`, set to unverified, and marked waived. Each move is audited as a `retiered` consent event. While the flag is off this changes nothing for users.
7. **Expiry is built but switched off.** After launch, the nightly lifecycle job starts the restriction clock (`restricted_at`, consent event `restricted`). After `RESTRICTED_PROFILE_EXPIRY_DAYS` (14) it deletes the profile, but only when `RESTRICTED_PROFILE_EXPIRY_ENABLED=true`. Until then it logs the profiles that are due. Turning deletion on is a launch decision, made after parents are told.

## Where this differs from the blueprint

- G-01's startup-guard acceptance test is intentionally not met: production may run with verification off until launch.
- There are no tagged test accounts and no purge job.
- Restricted mode blocks every learner feature, not only AI features.
- Expiry is off until switched on.

## Consequences

- Apply migration 032 **before** deploying this code, on dev and on production. The account-status check reads the new columns.
- At launch, set `CARD_VERIFICATION_REQUIRED=true`. Every child profile created during testing then needs a parent to verify. This is on the checklist in issue #43.
- Rollback: redeploy the previous release, which ignores the new columns. To undo the back-fill, use the SQL in the header of migration 032.
