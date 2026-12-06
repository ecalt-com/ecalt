"""
Unit tests for family profiles v2 (plans/family-profiles/netflix-profiles-v2.md):
parent-approved features, kid-safe age bands, sign-up intent, profile edit,
shared plan/budget and the public-surface exclusions. Every DB touch is mocked;
backend/.env points at production.
"""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

PARENT = "parent-uid"
PROFILE = "prof_abc123"
OTHER = "someone-else"


def _fake_db(fetchone=None, fetchall=None):
    cur = MagicMock()
    if isinstance(fetchone, list):
        cur.fetchone.side_effect = fetchone
    else:
        cur.fetchone.return_value = fetchone
    if isinstance(fetchall, list) and fetchall and isinstance(fetchall[0], list):
        cur.fetchall.side_effect = fetchall
    else:
        cur.fetchall.return_value = fetchall or []
    cur.__enter__ = lambda s: cur
    cur.__exit__ = MagicMock(return_value=False)
    conn = MagicMock()
    conn.cursor.return_value = cur

    @contextmanager
    def get_db():
        yield conn

    return get_db, cur


def _settings_row(age="child", features=None, chat=False, band=None, managed=True):
    return {"features": features or {}, "chat_enabled": chat, "content_age_band": band,
            "managed": managed, "age_group_flag": age}


# ── Effective features ───────────────────────────────────────────────────────

def test_child_defaults_turn_off_chat_marketplace_and_mind_signature():
    from app.services.child_features import effective_features
    f = effective_features("child", {}, False)
    assert f == {"chat": False, "explore": True, "marketplace": False,
                 "quiz": True, "mind_signature": False, "spark": True}


def test_teen_defaults_are_all_on():
    from app.services.child_features import FEATURES, effective_features
    assert effective_features("teen", {}, True) == {k: True for k in FEATURES}


def test_parent_choice_overrides_age_default():
    from app.services.child_features import effective_features
    f = effective_features("child", {"marketplace": True, "explore": False}, False)
    assert f["marketplace"] is True and f["explore"] is False


def test_chat_comes_from_chat_enabled_not_the_jsonb():
    from app.services.child_features import effective_features
    assert effective_features("teen", {"chat": False}, True)["chat"] is True
    assert effective_features("child", {"chat": True}, False)["chat"] is False


def test_unknown_and_non_boolean_values_are_ignored_when_reading():
    from app.services.child_features import effective_features
    f = effective_features("child", {"bogus": True, "explore": "no"}, False)
    assert "bogus" not in f and f["explore"] is True


def test_validate_feature_keys_rejects_unknown_key():
    from app.services.child_features import validate_feature_keys
    with pytest.raises(HTTPException) as e:
        validate_feature_keys({"explore": True, "hacking": True})
    assert e.value.status_code == 400 and e.value.detail["error"] == "unknown_feature"


def test_validate_feature_keys_rejects_non_boolean():
    from app.services.child_features import validate_feature_keys
    with pytest.raises(HTTPException):
        validate_feature_keys({"explore": "yes"})


# ── ensure_feature_allowed ───────────────────────────────────────────────────

def test_feature_gate_blocks_a_disabled_feature():
    from app.services.child_features import ensure_feature_allowed
    get_db, _ = _fake_db(fetchone=_settings_row(features={"explore": False}))
    with patch("app.services.child_features.get_db", get_db):
        with pytest.raises(HTTPException) as e:
            ensure_feature_allowed(PROFILE, "explore")
    assert e.value.status_code == 403
    assert e.value.detail["error"] == "feature_disabled"
    assert e.value.detail["feature"] == "explore"


def test_feature_gate_allows_an_enabled_feature():
    from app.services.child_features import ensure_feature_allowed
    get_db, _ = _fake_db(fetchone=_settings_row())
    with patch("app.services.child_features.get_db", get_db):
        ensure_feature_allowed(PROFILE, "quiz")  # no raise


def test_feature_gate_is_a_noop_for_accounts_and_guests():
    from app.services.child_features import ensure_feature_allowed
    get_db, _ = _fake_db(fetchone=None)  # no child_settings row
    with patch("app.services.child_features.get_db", get_db):
        ensure_feature_allowed(PARENT, "marketplace")
        ensure_feature_allowed(None, "marketplace")


def test_feature_gate_fails_open_on_lookup_error():
    from app.services.child_features import ensure_feature_allowed
    with patch("app.services.child_features.get_db", side_effect=RuntimeError("db down")):
        ensure_feature_allowed(PROFILE, "explore")


# ── Age bands ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("row,expected", [
    (_settings_row(age="child"), ["kids", "all"]),
    (_settings_row(age="teen"), ["kids", "teens", "all"]),
    (_settings_row(age="child", band="all"), None),
    (_settings_row(age="child", band="teens"), ["kids", "teens", "all"]),
    (_settings_row(age="teen", band="kids"), ["kids", "all"]),
    # A teen with their own login is only restricted by an explicit band.
    (_settings_row(age="teen", managed=False), None),
    (_settings_row(age="teen", managed=False, band="kids"), ["kids", "all"]),
])
def test_allowed_age_groups(row, expected):
    from app.services.child_features import allowed_age_groups
    get_db, _ = _fake_db(fetchone=row)
    with patch("app.services.child_features.get_db", get_db):
        assert allowed_age_groups(PROFILE) == expected


def test_allowed_age_groups_unrestricted_without_settings_or_uid():
    from app.services.child_features import allowed_age_groups
    get_db, _ = _fake_db(fetchone=None)
    with patch("app.services.child_features.get_db", get_db):
        assert allowed_age_groups(PARENT) is None
    assert allowed_age_groups(None) is None


def test_journey_age_check_hides_adult_journeys_from_a_child():
    from app.services.child_features import ensure_journey_age_ok
    get_db, _ = _fake_db(fetchone=[_settings_row(age="child"), {"uid": OTHER, "age_group": "adults"}])
    with patch("app.services.child_features.get_db", get_db):
        with pytest.raises(HTTPException) as e:
            ensure_journey_age_ok(PROFILE, "j1")
    assert e.value.status_code == 404


def test_journey_age_check_allows_the_profiles_own_journey():
    from app.services.child_features import ensure_journey_age_ok
    get_db, _ = _fake_db(fetchone=[_settings_row(age="child"), {"uid": PROFILE, "age_group": "adults"}])
    with patch("app.services.child_features.get_db", get_db):
        ensure_journey_age_ok(PROFILE, "j1")


def test_journey_age_check_allows_an_in_band_journey():
    from app.services.child_features import ensure_journey_age_ok
    get_db, _ = _fake_db(fetchone=[_settings_row(age="child"), {"uid": OTHER, "age_group": "kids"}])
    with patch("app.services.child_features.get_db", get_db):
        ensure_journey_age_ok(PROFILE, "j1")


# ── Shared plan and budget ───────────────────────────────────────────────────

def test_billing_uid_is_the_account_holder_for_a_profile():
    from app.services.subscription_service import billing_uid
    get_db, _ = _fake_db(fetchone={"parent_uid": PARENT})
    with patch("app.services.subscription_service.get_db", get_db):
        assert billing_uid(PROFILE) == PARENT


def test_billing_uid_is_unchanged_for_normal_accounts_without_a_query():
    from app.services.subscription_service import billing_uid
    with patch("app.services.subscription_service.get_db", side_effect=AssertionError("no query")):
        assert billing_uid(PARENT) == PARENT


def test_profile_pool_contains_parent_and_siblings():
    from app.services.subscription_service import get_profile_pool
    get_db, _ = _fake_db(fetchone={"parent_uid": PARENT},
                         fetchall=[{"child_uid": PROFILE}, {"child_uid": "prof_two"}])
    with patch("app.services.subscription_service.get_db", get_db):
        assert get_profile_pool(PROFILE) == [PARENT, PROFILE, "prof_two"]


def test_profile_pool_for_a_parent_without_profiles_is_just_the_parent():
    from app.services.subscription_service import get_profile_pool
    get_db, _ = _fake_db(fetchall=[])
    with patch("app.services.subscription_service.get_db", get_db):
        assert get_profile_pool(PARENT) == [PARENT]


def test_free_trial_messages_are_counted_across_the_family_pool():
    from app.services import subscription_service as ss
    from tests.conftest import FREE_TRIAL
    pool = [PARENT, PROFILE]
    with (
        patch.object(ss, "get_user_plan", return_value=FREE_TRIAL),
        patch.object(ss, "billing_uid", return_value=PARENT),
        patch.object(ss, "get_coupon_extras", return_value={"extra_credits_cents": 0.0, "bonus_messages": 0}),
        patch.object(ss, "_budget_members", return_value=pool),
        patch.object(ss, "count_lifetime_messages", return_value=6) as count,
    ):
        allowed, reason = ss.check_budget(PROFILE, context="chat")
    # The parent used 6 of the shared 6 messages, so the child can't start a fresh trial.
    count.assert_called_once_with(pool)
    assert (allowed, reason) == (False, "free_trial_exhausted")


def test_budget_spend_is_pooled_on_a_non_family_plan():
    from app.services import subscription_service as ss
    from tests.conftest import INDIVIDUAL
    pool = [PARENT, PROFILE]
    with (
        patch.object(ss, "get_user_plan", return_value=INDIVIDUAL),
        patch.object(ss, "billing_uid", return_value=PARENT),
        patch.object(ss, "get_coupon_extras", return_value={"extra_credits_cents": 0.0, "bonus_messages": 0}),
        patch.object(ss, "_budget_members", return_value=pool),
        patch.object(ss, "get_family_spend_cents", return_value=10_000.0) as spend,
    ):
        allowed, reason = ss.check_budget(PROFILE)
    spend.assert_called_once_with(pool)
    assert (allowed, reason) == (False, "budget_exhausted")


def test_budget_members_uses_the_family_roster_on_the_family_plan():
    from app.services import subscription_service as ss
    from tests.conftest import FAMILY
    with patch.object(ss, "get_family_member_uids", return_value=["a", "b"]):
        assert ss._budget_members("a", FAMILY) == ["a", "b"]


# ── Endpoints ────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    from app.main import app
    from app.core.auth import get_account_holder, get_parent_session
    app.dependency_overrides[get_parent_session] = lambda: PARENT
    app.dependency_overrides[get_account_holder] = lambda: PARENT
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def test_intent_is_recorded_for_an_adult(client):
    get_db, cur = _fake_db(fetchone=[
        {"age_group_flag": "adult", "profile_type": "account"},
        {"uid": PARENT, "signup_intent": "parent"},
    ])
    with patch("app.api.v1.endpoints.users.get_db", get_db):
        resp = client.patch("/api/v1/users/me/intent", json={"intent": "parent"})
    assert resp.status_code == 200
    assert resp.json()["signup_intent"] == "parent"
    assert any("signup_intent" in str(c) for c in cur.execute.call_args_list)


def test_intent_is_refused_for_a_minor(client):
    get_db, _ = _fake_db(fetchone={"age_group_flag": "teen", "profile_type": "account"})
    with patch("app.api.v1.endpoints.users.get_db", get_db):
        resp = client.patch("/api/v1/users/me/intent", json={"intent": "parent"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "not_an_adult"


def test_intent_rejects_other_values(client):
    resp = client.patch("/api/v1/users/me/intent", json={"intent": "admin"})
    assert resp.status_code == 422


def test_intent_route_requires_the_account_holder():
    """get_account_holder answers 403 parent_profile_required inside a child profile."""
    import inspect
    from app.api.v1.endpoints import users
    from app.core.auth import get_account_holder
    sig = inspect.signature(users.set_signup_intent)
    assert sig.parameters["uid"].default.dependency is get_account_holder


def test_settings_patch_rejects_unknown_feature(client):
    with patch("app.api.v1.endpoints.family.verify_parent_of"):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/settings",
                            json={"features": {"hacking": True}})
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "unknown_feature"


def test_settings_patch_merges_features_and_maps_chat(client):
    row = {"paused": False, "age_group_flag": "child", "chat_enabled": True,
           "content_age_band": None, "transcript_visibility": "summaries",
           "weekly_digest_enabled": True, "features": {"explore": False}}
    get_db, cur = _fake_db(fetchone=row)
    with (
        patch("app.api.v1.endpoints.family.verify_parent_of"),
        patch("app.api.v1.endpoints.family.get_db", get_db),
    ):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/settings",
                            json={"features": {"explore": False, "chat": True}})
    assert resp.status_code == 200
    sql = " ".join(str(c) for c in cur.execute.call_args_list)
    assert "child_settings.features ||" in sql           # merge, not replace
    assert "chat_enabled" in sql                          # chat goes to its own column
    feats = resp.json()["settings"]["features"]
    assert feats["explore"] is False and feats["chat"] is True


def test_changing_the_age_band_clears_cached_recommendations(client):
    row = {"paused": False, "age_group_flag": "child", "chat_enabled": False,
           "content_age_band": "kids", "transcript_visibility": "summaries",
           "weekly_digest_enabled": True, "features": {}}
    get_db, cur = _fake_db(fetchone=row)
    with (
        patch("app.api.v1.endpoints.family.verify_parent_of"),
        patch("app.api.v1.endpoints.family.get_db", get_db),
    ):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/settings",
                            json={"content_age_band": "kids"})
    assert resp.status_code == 200
    assert any("journey_recommendations" in str(c) for c in cur.execute.call_args_list)


def test_profile_edit_updates_name_and_avatar(client):
    get_db, cur = _fake_db(fetchone={"uid": PROFILE, "display_name": "Emma", "avatar": "fox"})
    with (
        patch("app.api.v1.endpoints.family.verify_parent_of"),
        patch("app.api.v1.endpoints.family.get_db", get_db),
    ):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/profile",
                            json={"display_name": "  Emma ", "avatar": "fox"})
    assert resp.status_code == 200 and resp.json()["display_name"] == "Emma"
    sql = str(cur.execute.call_args_list[0])
    assert "profile_type = 'profile'" in sql              # never edits a teen's own account


def test_profile_edit_rejects_unknown_avatar(client):
    with patch("app.api.v1.endpoints.family.verify_parent_of"):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/profile", json={"avatar": "../x"})
    assert resp.status_code == 400 and resp.json()["detail"]["error"] == "invalid_avatar"


def test_profile_edit_rejects_blank_name(client):
    with patch("app.api.v1.endpoints.family.verify_parent_of"):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/profile", json={"display_name": "   "})
    assert resp.status_code == 400 and resp.json()["detail"]["error"] == "invalid_name"


def test_profile_edit_404_when_not_a_managed_profile(client):
    get_db, _ = _fake_db(fetchone=None)
    with (
        patch("app.api.v1.endpoints.family.verify_parent_of"),
        patch("app.api.v1.endpoints.family.get_db", get_db),
    ):
        resp = client.patch(f"/api/v1/family/children/{PROFILE}/profile", json={"display_name": "Em"})
    assert resp.status_code == 404


def test_profile_edit_needs_parent_ownership(client):
    with patch("app.api.v1.endpoints.family.verify_parent_of",
               side_effect=HTTPException(status_code=403, detail="not your child")):
        resp = client.patch(f"/api/v1/family/children/{OTHER}/profile", json={"display_name": "X"})
    assert resp.status_code == 403


# ── Gated learner routes ─────────────────────────────────────────────────────

@pytest.fixture
def kid_client():
    """Signed in as a child profile whose parent turned every optional feature off."""
    from app.main import app
    from app.core.auth import get_active_user, get_optional_user
    app.dependency_overrides[get_active_user] = lambda: PROFILE
    app.dependency_overrides[get_optional_user] = lambda: PROFILE
    off = {k: False for k in ("chat", "explore", "marketplace", "quiz", "mind_signature", "spark")}
    with (
        patch("app.services.child_features.features_for", return_value=off),
        TestClient(app, raise_server_exceptions=False) as c,
    ):
        yield c
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path,body,feature", [
    ("/api/v1/explore/preview", {"question": "why is the sky blue"}, "explore"),
    ("/api/v1/quiz", {"concept": "c", "context": "x"}, "quiz"),
    ("/api/v1/mind-signature/generate", {}, "mind_signature"),
    ("/api/v1/spark", {"question": "why?", "session_id": "s1"}, "spark"),
])
def test_disabled_feature_returns_403_feature_disabled(kid_client, path, body, feature):
    resp = kid_client.post(path, json=body)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["error"] == "feature_disabled"
    assert resp.json()["detail"]["feature"] == feature


def test_marketplace_list_is_gated(kid_client):
    resp = kid_client.get("/api/v1/journeys/marketplace")
    assert resp.status_code == 403
    assert resp.json()["detail"]["feature"] == "marketplace"


def test_marketplace_filters_to_the_childs_band_and_is_not_publicly_cached():
    from app.main import app
    from app.core.auth import get_optional_acting_uid
    get_db, cur = _fake_db(fetchone={"n": 0}, fetchall=[])
    app.dependency_overrides[get_optional_acting_uid] = lambda: PROFILE
    try:
        with (
            patch("app.services.child_features.features_for",
                  return_value={"marketplace": True}),
            patch("app.api.v1.endpoints.journeys.allowed_age_groups", return_value=["kids", "all"]),
            patch("app.api.v1.endpoints.journeys.get_db", get_db),
            TestClient(app, raise_server_exceptions=False) as c,
        ):
            resp = c.get("/api/v1/journeys/marketplace?age_group=adults")
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "private, max-age=60"
    sql = " ".join(str(call) for call in cur.execute.call_args_list)
    assert "age_group = ANY" in sql
    # The client's age_group=adults is ignored: the only age_group param is the band.
    params = [a for call in cur.execute.call_args_list for a in call.args[1:] if isinstance(a, list)]
    assert any(["kids", "all"] in p for p in params)
    assert not any("adults" in str(p) for p in params)


def test_anonymous_marketplace_stays_publicly_cacheable():
    from app.main import app
    from app.core.auth import get_optional_acting_uid
    get_db, _ = _fake_db(fetchone={"n": 0}, fetchall=[])
    app.dependency_overrides[get_optional_acting_uid] = lambda: None
    try:
        with (
            patch("app.api.v1.endpoints.journeys.get_db", get_db),
            TestClient(app, raise_server_exceptions=False) as c,
        ):
            resp = c.get("/api/v1/journeys/marketplace")
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200
    assert "public" in resp.headers["cache-control"]


def test_child_profile_cannot_submit_to_the_marketplace():
    from app.main import app
    from app.core.auth import get_active_acting_uid
    app.dependency_overrides[get_active_acting_uid] = lambda: (PROFILE, PROFILE)
    try:
        with patch("app.api.v1.endpoints.journeys.assert_can_read_journey", return_value=None), \
                TestClient(app, raise_server_exceptions=False) as c:
            resp = c.post("/api/v1/journeys/j1/submit-to-marketplace")
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["error"] == "feature_disabled"


# ── Public surfaces ──────────────────────────────────────────────────────────

def test_public_signature_lookup_only_returns_adult_accounts():
    from app.services import mind_signature_service as ms
    get_db, cur = _fake_db(fetchone=None)
    with patch.object(ms, "get_db", get_db):
        assert ms.get_signature_by_hash("abc") is None
    sql = str(cur.execute.call_args_list[0])
    assert "profile_type = 'account'" in sql and "'adult'" in sql


def test_sitemap_excludes_child_profile_journeys():
    import inspect
    from app.api.v1.endpoints import sitemap
    assert "profile_type = 'profile'" in inspect.getsource(sitemap)


def test_popularity_scan_never_nominates_child_journeys():
    import inspect
    from app.services import scheduler
    src = inspect.getsource(scheduler._marketplace_popularity_scan)
    assert "profile_type = 'profile'" in src


# ── Quizzes off: steps must still be completable ─────────────────────────────

def test_quiz_off_for_a_profile_skips_the_quiz_gate_and_counts_as_read():
    from app.main import app
    from app.core.auth import get_active_user
    get_db, _ = _fake_db(fetchone={"completed_at": None})
    app.dependency_overrides[get_active_user] = lambda: PROFILE
    try:
        with (
            patch("app.api.v1.endpoints.progress.assert_can_read_journey"),
            patch("app.api.v1.endpoints.progress._journey_steps", return_value=[]),
            patch("app.api.v1.endpoints.progress._check_previous_steps_complete"),
            patch("app.api.v1.endpoints.progress._check_quiz_passed") as gate,
            patch("app.api.v1.endpoints.progress.feature_enabled", return_value=False),
            patch("app.api.v1.endpoints.progress.get_db", get_db),
            patch("app.api.v1.endpoints.progress._update_streak"),
            TestClient(app, raise_server_exceptions=False) as c,
        ):
            c.post("/api/v1/progress/j1/s1")
    finally:
        app.dependency_overrides.clear()
    gate.assert_not_called()


def test_quiz_on_still_gates_completion():
    from app.main import app
    from app.core.auth import get_active_user
    app.dependency_overrides[get_active_user] = lambda: PROFILE
    try:
        with (
            patch("app.api.v1.endpoints.progress.assert_can_read_journey"),
            patch("app.api.v1.endpoints.progress._journey_steps", return_value=[]),
            patch("app.api.v1.endpoints.progress._check_previous_steps_complete"),
            patch("app.api.v1.endpoints.progress._check_quiz_passed",
                  side_effect=HTTPException(status_code=412, detail="quiz_not_passed")) as gate,
            patch("app.api.v1.endpoints.progress.feature_enabled", return_value=True),
            TestClient(app, raise_server_exceptions=False) as c,
        ):
            resp = c.post("/api/v1/progress/j1/s1")
    finally:
        app.dependency_overrides.clear()
    gate.assert_called_once()
    assert resp.status_code == 412
