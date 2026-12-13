# ADR 0001: Card-verification production guard (G-01)

- **Status:** accepted
- **Date:** 13 December 2026
- **Owner:** CTO
- **Blueprint:** sections 14.4 and 15.2 (G-01), decision D7

## Context

Production runs with `CARD_VERIFICATION_REQUIRED=false` for testing. Before this change, that flag downgraded every minor to the `email_plus` tier in `required_verification_tier`. Two consequences:

1. Under-13s and Indian minors were activated with no card check.
2. The email-plus follow-up job then marked them `verification_status = 'verified'`. They would have stayed verified after the flag was switched back on.

The blueprint asks for three things. The app must refuse to start in production with verification off, unless a test allowlist is set. Profiles created while verification was off must be marked unverified and kept from AI features until verified. Unverified profiles must expire.

## Decision

1. **The policy and the waiver are separate.** `required_verification_tier` now returns the policy alone: `card` for under-13s everywhere and for minors in India. `card_verification_waived(parent_uid)` decides whether the card step is skipped:
   - Outside production, with the flag off, the step is skipped for everyone.
   - In production, it is skipped only for parent uids in `CARD_VERIFICATION_TEST_ACCOUNTS`.

   A waived profile keeps tier `card` and gets `child_settings.verification_waived_at`. In production it also gets `test_account = true`. It gets no email-plus follow-up.
2. **Startup guard.** `check_card_verification_guard()` runs in the app's lifespan. It raises if `ENVIRONMENT=production`, `CARD_VERIFICATION_REQUIRED=false` and the allowlist is empty.
3. **Restricted mode is computed on each request.** `assert_account_active` (behind `get_active_user`) blocks a waived, unverified card-tier profile as soon as the waiver no longer covers its parent. That happens when the flag is switched on, or when the parent is not on the allowlist. Blocking every learner route is stricter than blocking AI features only, and it also meets the rule that the profile "cannot generate any new data".
4. **Same error code.** The block returns 403 `consent_pending` with `reason: "verification_required"`. Existing clients already handle `consent_pending`, and the parent dashboard already shows "verification required", because the tier is `card` and the profile is not verified.
5. **Consent state.** `child_settings` gains `verified_method`, `verifier`, `verification_waived_at`, `restricted_at` and `test_account`. Every verification path (card, paid subscription, email-plus follow-up) records the method and the verifier.
6. **Back-fill (migration 032).** Any minor that policy puts on the card tier but is stored as `email_plus` is moved to `card`, set to unverified, and marked waived. Each move is audited as a `retiered` consent event.
7. **Expiry is built but switched off.** The nightly lifecycle job starts the restriction clock (`restricted_at`, consent event `restricted`). After `RESTRICTED_PROFILE_EXPIRY_DAYS` (14) it deletes the profile, but only when `RESTRICTED_PROFILE_EXPIRY_ENABLED=true`. Until then it logs the profiles that are due. Deleting real children's data needs a parent notice first, which is not built yet. The switch is a management decision. Test-account profiles are purged after `TEST_PROFILE_PURGE_DAYS` (30).

## Where this differs from the blueprint

- The blueprint's default is expiry on after 14 days. Here expiry is off until switched on (decision 7).
- Restricted mode blocks every learner feature, not only AI features (decision 3).

## Consequences

- **Production deploy order.** Set `CARD_VERIFICATION_TEST_ACCOUNTS` to the testers' parent uids, or set `CARD_VERIFICATION_REQUIRED=true`, **before** deploying this code. Otherwise the app will not start.
- After migration 032 and the deploy, real families' unverified card-tier children are blocked until a parent verifies by card or holds a paid subscription. Testers' profiles keep working.
- Rollback: redeploy the previous release, which ignores the new columns. To undo the back-fill, use the SQL in the header of migration 032.
