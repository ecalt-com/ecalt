# Family Profiles v2 — Netflix-style "one login, many learners"

> **Status 2026-12-02: implemented on `feature/dev`** (backend A1–A7, frontend B1–B5, tests; E2E spec written). Deviations from the draft below: no 60 s cache on `ensure_feature_allowed` (it reads one row per call, so there's nothing to invalidate across workers); `language_switch` dropped (non-adults can't change language anyway); feature changes aren't written to `consent_events` (its action list has no suitable value and chat toggles never were); with quizzes off the step-complete gate is skipped; child journeys are also excluded from the sitemap and the popularity scan; child profiles can't submit to the marketplace. Still to do: apply `026` to dev and prod, run the E2E on dev, legal copy review.

**Drafted:** 2026-12-02 · **Branch:** `feature/dev` · **Next migration:** `migrations/026_family_profiles_v2.sql`
**Builds on:** `README.md` (v1, implemented 2026-10-11) and `plans/parental-accounts/`. Read v1 §2 before starting.

## 0. Requirements

```
Google Account (Parent)
 ├─ Parent profile (adult learner): own history, own AI chats, own achievements
 ├─ Child profile: Emma (10): kid-safe learning, parent-approved features, separate progress
 └─ Child profile: Liam (8): separate progress, separate recommendations
```
Required flow:
1. The user signs in with Google; an account is created if none exists.
2. The app asks: **"I'm learning for myself"** or **"I'm a parent creating a child profile"**.
3. A parent can create one or more child profiles.
4. **Every app launch** shows: *Continue as Parent / Continue as Emma / Continue as Liam*.
5. Each profile has its own progress, AI conversation history, badges and recommended lessons.
6. Children have no email or password. The parent owns and controls every child profile.

## 1. What already exists (do NOT rebuild)

v1 already delivers most of the data model and security. Verified in code on 2026-12-02:

| Requirement | Status | Where |
|---|---|---|
| Child profile with no login (a `users` row, `profile_type='profile'`, uid `prof_<hex>`, `email NULL`) | ✅ | `endpoints/family.py:143` `create_child`, `services/profile_service.py` |
| Parent token + `X-Profile-Id` resolves to the profile uid, so every learner endpoint is profile-aware | ✅ | `core/auth.py` `get_optional_user` (~l.195), `get_account_holder` (l.240), `get_parent_session` (l.326) |
| Parent PIN (scrypt, lockout, 15-min `X-Parent-Unlock` token) | ✅ | `family.py:329–392`, `profile_service.py` |
| "Who's learning?" picker | ✅ (but it remembers the last choice per device; see G2) | `frontend/src/pages/Profiles.tsx`, `lib/ProfileContext.tsx`, `lib/profileStore.ts` |
| Kid-mode route guard + disclosure notice | ✅ | `components/family/ProfileRouting.tsx` |
| Separate progress / chats / badges / recommendations | ✅ (every learner table is keyed by uid; `journey_recommendations` is keyed by uid) | — |
| Per-child interests onboarding (WhatsApp step skipped in kid mode) | ✅ | `components/OnboardingModal.tsx`, `ProfileContext.tsx` |
| Parent controls: pause, chat on/off, `content_age_band`, transcript visibility, digest | ✅ | `family.py:1075` `ChildSettingsPatch` |
| Parent dashboard (overview, activity, transcripts), consent, export, delete, claim at 13+ | ✅ | `pages/Family.tsx`, `pages/FamilyChild.tsx`, `family.py` |
| Verifiable consent for under-13s (card, or a paid subscription) | ✅ | `family.py` `_paid_subscription`, `/verify/card` |
| Family-plan seats + shared AI budget | ✅ (family plan only) | `subscription_service.get_family_member_uids` |
| Profile journeys not publicly shareable | ✅ | `endpoints/share.py:49` |
| Profile switch = full reload, so React state and caches can't leak between profiles | ✅ | `ProfileContext.switchTo` → `window.location.assign('/learn')` |

## 2. Gaps this plan closes

| # | Gap | Why it matters |
|---|---|---|
| G1 | No **"learning for myself / I'm a parent"** step after sign-up. Parents only find child profiles via `/family` or the nav. | Requirement 2 |
| G2 | The picker shows **once per device**: the choice is kept in `localStorage` forever (`profileStore.setAccount`). | Requirement 4: picker on every launch |
| G3 | "Parent-approved features" only covers **chat**. Explore, marketplace, quizzes, Mind Signature and spark are always on. | Requirement: parent-approved features |
| G4 | Kid-safe content is enforced **only in Explore and generation**. `/journeys/marketplace` returns `age_group='adults'` journeys to child profiles, and `/journeys/recommendations` is not filtered by the profile's age band. | Requirement: kid-safe learning |
| G5 | `GET /mind-signature/verify/{hash}` is public and is **not blocked for child profiles**. | Child data must not be exposed publicly |
| G6 | There's no endpoint to **edit a child profile's name or avatar**. They're set once at creation. | Netflix-style "Manage profiles" |
| G7 | On non-family plans **each child profile gets its own free trial** (open v1 follow-up). | Billing should follow the account holder, not the profile |
| G8 | No "Manage profiles" entry on the picker, and no per-device **"keep this device on Emma's profile"** option. | Netflix UX; shared kid tablets |

**Backend conventions to follow** (`backend/.claude/CLAUDE.md`): structured errors `detail={"error","message"}`; endpoints that await nothing are plain `def` (prod runs one worker; sync DB in `async def` stalls everything); new error codes (`feature_disabled`, `unknown_feature`, `not_an_adult`) get added to the "Known codes" list there; new routes are automatically 403 for school students (`core/school_auth.py` allowlist) — keep it that way.

Out of scope: teen self-managed profile locks, school students (`stu_` uids have no family profiles), and changes to the consent tiers.

## 3. Decisions (defaults; flag any you want changed)

| # | Decision | Default chosen |
|---|---|---|
| D1 | Where to ask the intent question | A new `PostSignInPhase = 'intent'`, shown **after** `birth_year` and **only to adults** (minors can't create profiles), **only once** (stored on the user). |
| D2 | What "every launch" means | Every **new browser session / PWA window** (`sessionStorage` is empty) **and** every fresh sign-in. Reloads in the same tab keep the profile. |
| D3 | Can a picker on a fresh launch go straight into a child profile without a PIN? | **Yes** (like Netflix). Going to the **parent** profile from a fresh launch or from a child profile needs the PIN, as today. |
| D4 | Device lock | An opt-in, parent-set "Keep this device on {child}" option. While it's on, the picker is skipped on launch and leaving needs the PIN. It's stored in `localStorage` (this device only). |
| D5 | Feature permissions model | A `child_settings.features jsonb` holding an allowlist of known keys, with **age-based defaults** computed server-side. Explicit columns stay for the existing controls (`chat_enabled` is kept, not migrated). |
| D6 | Billing | Child profiles **use the account holder's plan and budget on every plan** (generalise `get_family_member_uids` beyond the family plan). The plan's profile count is capped by `MAX_CHILDREN_PER_PARENT` (5). |
| D7 | Age-band enforcement | Server-side. Never trust a client `age_group` query param for a child profile. |

---

## 4. Phase A — Backend

### A1. Migration `migrations/026_family_profiles_v2.sql`

Follow the style of `025_content_language.sql` and make every statement idempotent.

```sql
-- G1: remember the sign-up intent answer so it's asked once.
ALTER TABLE public.users
  ADD COLUMN IF NOT EXISTS signup_intent text
  CHECK (signup_intent IN ('self', 'parent'));

-- G3: parent-approved features (allowlist; NULL key = age default).
ALTER TABLE public.child_settings
  ADD COLUMN IF NOT EXISTS features jsonb NOT NULL DEFAULT '{}'::jsonb;
```
Apply it to **dev Supabase first** (`mofngx…`, see memory `project_local_dev_database`), then prod. No backfill: an empty `{}` means "age defaults".

### A2. Sign-up intent (G1)

- `endpoints/users.py`:
  - Add `signup_intent: Optional[str]` to the `UserProfile` response model (l.~71), selected from `users`.
  - New `PATCH /users/me/intent` with body `{intent: 'self'|'parent'}` and dependency `get_account_holder`. Return 403 `not_an_adult` if `age_group_flag != 'adult'`. Writes `signup_intent`. If the intent is `parent`, it **does not** set `role='parent'`; that still happens on the first `create_child` (keeps today's meaning of `role`).
  - Existing users: `signup_intent IS NULL`. The frontend must **not** show the question to accounts that already have profiles or `role='parent'`. Treat those as answered (see B1).

### A3. Feature permissions (G3)

New module `app/services/child_features.py`:
```python
FEATURES = ("chat", "explore", "marketplace", "quiz", "mind_signature", "spark", "language_switch")

DEFAULTS = {
    "child": {"chat": False, "explore": True, "marketplace": False, "quiz": True,
              "mind_signature": False, "spark": True, "language_switch": True},
    "teen":  {k: True for k in FEATURES},
}

def effective_features(age_group: str, stored: dict, chat_enabled: bool) -> dict[str, bool]:
    """Age defaults overlaid with the parent's stored choices; `chat` mirrors
    the existing child_settings.chat_enabled column (single source of truth)."""

def ensure_feature_allowed(uid: str, feature: str) -> None:
    """No-op for non-profile uids. For a managed profile, raise
    403 {"error": "feature_disabled", "feature": feature, "message": ...}.
    60 s cache keyed by uid, like core/auth._status_cache; invalidate on PATCH.
    The invalidator MUST go through core/cache_bus.register/publish, or
    other uvicorn workers keep serving stale permissions (WEB_CONCURRENCY>1)."""
```
- Keep `ensure_chat_allowed` (`core/auth.py`) as is and make it delegate to `ensure_feature_allowed(uid, "chat")`, so `chat.py:46` keeps working.
- Call `ensure_feature_allowed` at the top of:
  - `explore.py` main POST → `"explore"`
  - `journeys.py` `/marketplace` (only when `uid` resolves to a profile) → `"marketplace"`. Also block marketplace **clone/like** routes for profiles: find the POSTs at `journeys.py:634/683/760` and check which are marketplace actions.
  - `quiz.py:45` generate → `"quiz"` (review items in `review.py` stay allowed; they're spaced repetition of journeys already taken)
  - `mind_signature.py` `/generate` and `/generate/force` → `"mind_signature"`
  - `spark.py` → `"spark"` (signed-in profile path only)
  - the language-setting endpoint (`language_service` / `users.py` content-language PATCH) → `"language_switch"`
- `ChildSettingsPatch` (`family.py:1075`): add `features: Optional[dict[str, bool]]`. Reject unknown keys with 400 `unknown_feature`. A `chat` key writes `chat_enabled` (not into the jsonb). Merge it into the stored jsonb with `features || %s::jsonb`, write a `consent_events` row (`action='settings_changed'`, `details={"features": {...}}`), and invalidate the cache. Keep the existing `get_parent_session` dependency (PIN unlock).
- Add `features` (effective values) to:
  - `GET /family/children` list items, which the dashboard uses (v1 gotcha: there's no per-child settings GET)
  - `GET /family/profiles` items, so the frontend can hide nav entries
  - `GET /users/me` when resolved to a profile (`features` field; `null` for accounts)

### A4. Kid-safe content enforcement (G4)

New helper in `child_features.py` (or reuse `explore.py:29` logic and move it to a service):
```python
def allowed_age_groups(uid: Optional[str]) -> Optional[list[str]]:
    """None = no restriction (accounts, guests). For a profile, from
    child_settings.content_age_band, else from age_group_flag:
      kids  -> ['kids', 'all']
      teens -> ['kids', 'teens', 'all']
      adults/all -> None"""
```
- `/journeys/marketplace` (`journeys.py:564`): when `allowed_age_groups(uid)` is not None, add `age_group = ANY(%s)` and **ignore** a broader `age_group` query param. **Also fix the caching**: the response varies by `uid`, but it sends `Cache-Control: public, s-maxage=300`. When `uid` is set, send `private, max-age=60` instead. Without this, a CDN could serve one user's response to another (check whether the Vercel rewrite caches it; either way the header is wrong).
- `/journeys/recommendations` (`journeys.py:354`): filter the cached and freshly built list by `allowed_age_groups`. When the band changes (settings PATCH), delete that profile's `journey_recommendations` row.
- Keep the existing journey-access rules: every new or changed query that pools journeys across users keeps `school_id IS NULL`, and `assert_can_read_journey` still runs first (`services/journey_access.py`). The age-band check comes **after** it.
- `GET /journeys` list (l.207) and `GET /journeys/{id}` (l.806): for a profile, a journey whose `age_group` isn't allowed returns 404 **unless the profile owns it** (it generated it itself) or it's in the profile's progress. A child opening an adult share link gets "not available".
- Chat and quiz prompts are already age-calibrated (`chat_service.py:218–232`, `quiz_service.py:52`). No change, but add a test that a `prof_` child uid takes the child branch.

### A5. Block public exposure of child data (G5)

- `mind_signature.py:56` `verify_signature`: join to `users`. If `profile_type = 'profile'` or `age_group_flag <> 'adult'`, return **404** (the same response as "not found", so it doesn't reveal that a child exists).
- Grep for any other unauthenticated route that returns per-user data: `passport.py`, `share.py`, `sitemap.py`, `notifications.py` open tracking. Apply the same rule and list what you checked in the PR.

### A6. Edit a child profile (G6)

`PATCH /family/children/{child_uid}/profile` with body `{display_name?: str(1..40), avatar?: str(<=32)}`, dependency `get_parent_session`, `verify_parent_of`. Validate `avatar` against the same allowed set the frontend uses (`frontend/src/lib/avatars.ts`); mirror the list in Python. Returns the updated picker item.

### A7. Billing follows the account holder (G7)

- `subscription_service.py`:
  - New `billing_uid(uid) -> str`. For `profile_type='profile'` it returns the active `family_links.parent_uid`; otherwise it returns `uid`. Cache for 60 s, with the invalidator registered on `core/cache_bus` and called from wherever `invalidate_profile_cache` is called (profile delete/revoke/claim).
  - `get_plan` (l.~303) resolves the plan for `billing_uid(uid)`.
  - `check_budget` / `record_usage`: the free-trial message counter and the token budget use **the family pool** (`get_family_member_uids(billing_uid(uid))`) on **all** plans, not only `plan_id='family'` (l.320 / 477 / 691). Usage rows still record the **profile** uid, so the parent dashboard shows per-child usage.
  - The free trial is no longer granted per profile. Check whatever creates trial rows (grep `free_trial` in `users.py` sign-up and in `create_child`) and make sure `create_child` doesn't start a new trial.
- Tests must cover: a child profile on the parent's Pro plan gets Pro limits; a child on a parent's free trial **shares** the parent's trial counter; usage rows are attributed to the child uid.
- Prod has 0 child profiles that would change plans (v1 memory: 0 `family_links` at drafting). Re-check with `SELECT count(*) FROM users WHERE profile_type='profile'` before deploying, and ask the user before running anything on prod.

### A8. Backend tests

Add to `tests/unit/test_profiles.py`, or a new `tests/unit/test_profiles_v2.py`. **Patch `get_db` in every test.** Run with `DATABASE_URL=postgresql://x:y@127.0.0.1:1/none pytest`, because `backend/.env` points at a real DB. The suite is green (941 passed per `backend/.claude/CLAUDE.md`) and must stay green. Patch settings flags such as `ENABLE_MANAGED_CHILDREN` explicitly; don't rely on `.env`. Tests built before the status lookups use the `active_account` fixture.

- intent: adult sets self/parent; minor gets 403; a profile header gets 403 (account-holder only)
- features: defaults per age group; PATCH merge; unknown key 400; `chat` key maps to `chat_enabled`; each gated endpoint returns 403 `feature_disabled` for a child profile and is unaffected for accounts
- age bands: marketplace filters for a `kids` band and ignores `?age_group=adults`; recommendations are filtered; `GET /journeys/{adult_id}` returns 404 for a child profile and 200 for its own journey; marketplace `Cache-Control` is `private` when signed in
- mind signature verify returns 404 for a profile and 200 for an adult
- profile edit: owner OK, other parent 403/404, bad avatar 400, missing unlock 403 `parent_unlock_required`
- billing: covered in A7

---

## 5. Phase B — Frontend

Conventions: see `frontend/CLAUDE.md`. Dark-mode test every screen. Use `glass-card`, `btn-primary` and the violet accent as in `Profiles.tsx`.

### B1. Intent step after sign-up (G1)

- `lib/AuthContext.tsx`:
  - Extend `PostSignInPhase` (l.22) with `'intent'`.
  - After the `birth_year` phase resolves for an **adult** (where it currently calls `setPostSignInPhase('none')`, around l.264–274), go to `'intent'` when `profile.signup_intent == null && profile.role !== 'parent'`. Otherwise go to `'none'`.
  - Add `completeIntent(intent: 'self'|'parent')`, which calls `PATCH /users/me/intent` and then sets the phase to `'none'`.
- New `components/auth/IntentGate.tsx`, rendered in `App.tsx` next to `BirthYearGate` (l.155):
  - Title "Who's learning on ECALT?". Two large cards: **"I'm learning for myself"** and **"I'm a parent setting up my child"**. Small print under the second: "You can do both. Your own learning stays separate from your children's."
  - `self` → `completeIntent('self')` → the normal interests onboarding.
  - `parent` → `completeIntent('parent')` → navigate to `/family?add=1&first=1`. The existing `AddChildWizard` (steps `pin → details → consent → done`) runs. On **done** with `first=1`, go to `/profiles` (not `/family`) so the parent immediately sees "Continue as Parent / Continue as Emma".
  - Skip the parent's own interests onboarding on the parent path until they first pick their own profile. `OnboardingModal` then opens via the existing `onboarding_done === false` check.
- The question must not appear for school students (`isStudentUid`), minors, or accounts that already have profiles.

### B2. Picker on every launch (G2, D2–D4)

Change `lib/profileStore.ts`:
- Split today's single `localStorage` key into:
  - `sessionStorage['ecalt.activeProfile.<accountUid>']`: **this launch's** choice. Reload-safe and cleared when the tab or PWA window closes.
  - `localStorage['ecalt.lastProfile.<accountUid>']`: the last used profile. Only used to highlight a tile and order the picker.
  - `localStorage['ecalt.deviceLock.<accountUid>']`: a child uid when device lock is on (D4).
- `setAccount(uid)`: `_activeProfileId = deviceLock ?? sessionChoice ?? null`.
- `setActiveProfile(p)` writes the session key and the last-used key. Keep the existing "clear parent unlock when entering a child" rule.
- **Migration of the old key:** on first load, delete the legacy `ecalt.activeProfile.<uid>` `localStorage` value. Do **not** carry it into the session. If it held a child uid, keep that child's tile highlighted but still show the picker. Document why in a comment: a device left in a child's profile used to stay there forever. With v2 the picker shows, and the parent tile still needs the PIN, so nothing gets weaker.
- Sign-out (`AuthContext` sign-out path): clear this account's session key and the unlock. Keep last-used and device lock.

Change `lib/ProfileContext.tsx`:
- `needsPicker` stays `loaded && profiles.length > 0 && choice === null`. It now becomes true on every launch.
- `refresh()`: keep the "just unlocked → parent is active" shortcut (needed right after the first child is created in B1).
- `switchTo` PIN rule is unchanged: PIN when leaving a child, or when picking the parent with no choice yet. **Add:** PIN when device lock is on, whatever the target.
- New `setDeviceLock(childUid | null)`, which always requires `ensureParentUnlock`.

Change `pages/Profiles.tsx`:
- Header "Who's learning?". Tile captions become **"Continue as {first name}"** for screen readers (`aria-label`); the visible caption stays the name.
- Order: the parent first, then children by `created_at`. Highlight the `lastProfile` tile.
- Footer link **"Manage profiles"** (hidden in kid mode). It asks for the PIN (`ensureParentUnlock`), then opens `/family`.
- The existing "Add a child" tile is unchanged.

Accounts **without** child profiles: no picker, no change (`needsPicker` stays false).

### B3. Parent-approved features UI (G3)

- `lib/familyApi.ts`: add `features: Record<FeatureKey, boolean>` to the `PickerProfile` and child list types, plus `updateChildFeatures(uid, partial)` (PATCH settings `{features}`) and `updateChildProfile(uid, {display_name, avatar})`.
- `pages/FamilyChild.tsx`, Settings tab: a new **"What {name} can use"** card with one toggle per feature and a one-line description each, e.g.:
  - AI tutor chat: "Ask the AI questions in chat"
  - Explore: "Ask any question to start a new journey"
  - Community journeys: "Browse journeys made by other learners"
  - Quizzes
  - Mind Signature: "A summary of their learning strengths"
  - Spark: "Quick one-question answers on the home page"
  - Change learning language
  
  The existing chat toggle moves into this card (it still writes `chat_enabled` server-side). Show "Default for age {n}" hints. Edits go through the existing PIN-unlock request path (`api.ts` retries on `parent_unlock_required`).
- Kid mode: `Navigation.tsx` (l.68–83) and the Home/Learn entry points hide disabled features using `activeProfile.features` (from `GET /family/profiles`). Add `features` to `ActiveProfile` in `ProfileContext`.
- Handle `403 feature_disabled` everywhere a gated call is made (Explore, Marketplace, quiz start, Mind Signature, spark, language). Show a friendly inline "Ask your grown-up to turn this on" card (reuse the existing `chat_disabled` inline pattern in Chat). Add a helper in `api.ts` next to `apiErrorCode()`.

### B4. Edit child profile (G6)

`FamilyChild.tsx`, Overview header: an **Edit** button opens a modal with the name and the same avatar grid as `AddChildWizard` (extract that grid into a shared `components/family/AvatarPicker.tsx`). Save calls `updateChildProfile`, then `useProfiles().refresh()`.

### B5. Device lock (G8)

`FamilyChild.tsx`, Settings: **"Keep this device on {name}'s profile"** toggle, labelled "only affects this device". Turning it on calls `setDeviceLock(uid)` and switches into that profile. In kid mode with the lock on, the avatar menu shows "Switch profile (grown-up PIN)".

---

## 6. Phase C — E2E (Playwright on dev, dark mode)

Per memory `feedback_e2e_per_feature` and `reference_playwright_e2e_setup` (Vercel SSO bypass + custom-token→localStorage auth on `ecalt-dev.vercel.app`). Use a **dedicated test parent account on dev**. Never use prod.

New spec `frontend/e2e/family-profiles-v2.spec.ts`:
1. **New parent:** a fresh adult account → IntentGate → "I'm a parent" → set PIN → add "Emma" (10) → lands on `/profiles` with 2 tiles. (A card-tier under-13 profile shows "Needs verification"; that's expected on dev unless the test account has a paid plan.) Prefer a teen profile (14) for the happy path so it's active immediately.
2. **Every launch:** pick Emma → reload (stays Emma) → open a **new browser context with the same auth** (new session) → the picker shows again.
3. **PIN:** from Emma, pick the parent → PIN prompt → wrong PIN error → right PIN → parent.
4. **Isolation:** as Emma, start a journey step and send one chat. As the parent, verify the history doesn't show them. Switch back and they're there. Recommendations are fetched per profile; their requests carry different `X-Profile-Id`.
5. **Features:** as the parent, turn Explore off for Emma → as Emma, the Explore entry is hidden and a direct `/explore` POST gets the friendly card (403 `feature_disabled`).
6. **Kid-safe:** as a child profile, Marketplace contains no `adults` journeys.
7. **Edit:** rename Emma → the picker shows the new name.
8. **Self path:** a fresh adult → "learning for myself" → no picker, normal onboarding.

Record in dark mode (memory `feedback_dark_mode_testing`).

---

## 7. Rollout

1. Implement on `feature/dev`. Run backend tests (dead-DB URL, above) and `npm run build`. Update `backend/.claude/CLAUDE.md` (family-profiles section, error codes) and `frontend/CLAUDE.md` if it documents profile behaviour. Commit **without Claude/Anthropic attribution** (user rule) and push (memory `feedback_push_when_finished`).
2. Apply `026` to **dev** Supabase, then let Railway dev auto-deploy and Vercel dev deploy. Run the E2E.
3. Prod: **ask the user first.** Apply `026` to prod, then merge `feature/dev → master`.
4. Still pending from v1, and not part of this plan's code: legal copy review, then the `CONSENT_POLICY_VERSION` bump in `core/jurisdiction.py`. The new features (feature controls, shared plan) are worth mentioning in the Parents page / Privacy Policy copy (`pages/Parents.tsx`, `pages/PrivacyPolicy.tsx`). Draft the copy changes in the PR description for legal review; don't bump the version.
5. Update `backend/plans/family-profiles/README.md` with a "v2" row in the phase table and link to this file.

## 8. Acceptance criteria

- [ ] A new adult sees the intent question exactly once. Minors, school students and existing parents never see it.
- [ ] The "parent" path ends on the picker with the parent and the new child.
- [ ] Every new session/window of an account with child profiles opens on the picker. A reload keeps the profile. Device lock skips the picker.
- [ ] Entering the parent profile from the picker (fresh launch) or from a child always needs the PIN.
- [ ] Progress, chats, badges/passport, recommendations and Mind Signature are fully separate per profile (E2E step 4).
- [ ] Each gated feature can be turned off per child and is enforced **server-side** (403 `feature_disabled`), not only hidden.
- [ ] Child profiles never receive journeys outside their age band from marketplace, recommendations or direct GET. The marketplace response isn't publicly cached when personalised.
- [ ] A child's Mind Signature verification link returns 404.
- [ ] The parent can rename a child and change its avatar.
- [ ] Child profiles use the parent's plan and shared budget; no per-child free trial.
- [ ] Unit tests added and passing (pre-existing failures unchanged); E2E green on dev in dark mode.

## 9. File checklist

**Backend:** `migrations/026_family_profiles_v2.sql` · `app/services/child_features.py` (new) · `app/core/auth.py` (`ensure_chat_allowed` delegates) · `app/api/v1/endpoints/{users,family,explore,journeys,quiz,mind_signature,spark}.py` · language PATCH endpoint · `app/services/subscription_service.py` · `tests/unit/test_profiles_v2.py` (new)

**Frontend:** `src/lib/{AuthContext.tsx,profileStore.ts,ProfileContext.tsx,familyApi.ts,api.ts}` · `src/components/auth/IntentGate.tsx` (new) · `src/components/family/AvatarPicker.tsx` (new, extracted) · `src/components/family/AddChildWizard.tsx` (use AvatarPicker; `first=1` → `/profiles`) · `src/pages/{Profiles,Family,FamilyChild}.tsx` · `src/components/Navigation.tsx` · `src/App.tsx` · gated pages (Explore, Marketplace, quiz entry, Mind Signature, Home spark, language setting) · `e2e/family-profiles-v2.spec.ts` (new)
