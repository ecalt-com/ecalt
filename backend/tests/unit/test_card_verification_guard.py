"""EVE blueprint G-01, as decided in ADR 0001: card verification stays off in
production until launch (no startup guard). Profiles whose card step is skipped
meanwhile keep the 'card' tier and are marked waived, so when verification is
switched on they are blocked until a parent verifies, instead of counting as
verified.
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from tests.conftest import TEST_UID

CHILD_UID = "prof_g01child"
CURRENT_YEAR = datetime.now().year


@pytest.fixture
def testing_mode(monkeypatch):
    """Production as it runs today: card verification switched off."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "NOTIFICATION_SIGNING_SECRET", "test-secret")
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(settings, "CARD_VERIFICATION_REQUIRED", False)
    return settings


@pytest.fixture
def launched(testing_mode, monkeypatch):
    """After launch: card verification switched on."""
    monkeypatch.setattr(testing_mode, "CARD_VERIFICATION_REQUIRED", True)
    return testing_mode


def _mock_db(mock_get_db, fetchone_results=None, fetchall_results=None):
    mock_cur = MagicMock()
    mock_cur.__enter__ = lambda s: mock_cur
    mock_cur.__exit__ = MagicMock(return_value=False)
    if isinstance(fetchone_results, list):
        mock_cur.fetchone.side_effect = fetchone_results
    else:
        mock_cur.fetchone.return_value = fetchone_results
    if fetchall_results is not None:
        mock_cur.fetchall.return_value = fetchall_results
    mock_conn = MagicMock()
    mock_conn.__enter__ = lambda s: mock_conn
    mock_conn.__exit__ = MagicMock(return_value=False)
    mock_conn.cursor.return_value = mock_cur
    mock_get_db.return_value.__enter__ = lambda s: mock_conn
    mock_get_db.return_value.__exit__ = MagicMock(return_value=False)
    return mock_cur


# ── Production keeps running with verification off ────────────────────────────

def test_production_starts_with_verification_off(testing_mode):
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/v1/health").status_code in (200, 503)


def test_tier_is_policy_and_waiver_follows_the_flag(testing_mode, monkeypatch):
    from app.core.jurisdiction import card_verification_waived, required_verification_tier
    assert required_verification_tier("IN", 15) == "card"
    assert card_verification_waived()
    monkeypatch.setattr(testing_mode, "CARD_VERIFICATION_REQUIRED", True)
    assert not card_verification_waived()


@pytest.mark.parametrize("required,tier,status,waived_at,expected", [
    (True, "card", "unverified", "2026-12-01", True),
    (True, "card", "pending", "2026-12-01", True),
    (True, "card", "verified", "2026-12-01", False),   # verified ends it
    (True, "card", "unverified", None, False),         # never skipped: normal card flow
    (True, "email_plus", "unverified", "2026-12-01", False),
    (False, "card", "unverified", "2026-12-01", False),  # still testing: usable
])
def test_restricted_for_verification(testing_mode, monkeypatch,
                                     required, tier, status, waived_at, expected):
    from app.core.jurisdiction import restricted_for_verification
    monkeypatch.setattr(testing_mode, "CARD_VERIFICATION_REQUIRED", required)
    assert restricted_for_verification(tier, status, waived_at) is expected


# ── Request path ──────────────────────────────────────────────────────────────

def _status_row(**overrides):
    row = {
        "account_status": "active", "paused": False,
        "verification_tier": "card", "verification_status": "unverified",
        "verification_waived_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
    }
    row.update(overrides)
    return row


def _check(uid, row):
    from app.core import auth
    auth._status_cache.pop(uid, None)
    try:
        with patch("app.core.database.get_db") as mock_get_db:
            _mock_db(mock_get_db, row)
            auth.assert_account_active(uid)
    finally:
        auth._status_cache.pop(uid, None)


def test_waived_profile_usable_while_testing(testing_mode):
    _check(CHILD_UID, _status_row())


def test_waived_profile_blocked_after_launch(launched):
    with pytest.raises(HTTPException) as exc:
        _check(CHILD_UID, _status_row())
    assert exc.value.status_code == 403
    assert exc.value.detail["error"] == "consent_pending"
    assert exc.value.detail["reason"] == "verification_required"


def test_verified_profile_not_blocked_after_launch(launched):
    _check(CHILD_UID, _status_row(verification_status="verified"))


def test_ordinary_account_unaffected(launched):
    _check("adult-uid", {"account_status": "active", "paused": False,
                         "verification_tier": None, "verification_status": None,
                         "verification_waived_at": None})


# ── Profile creation ──────────────────────────────────────────────────────────

@pytest.fixture
def family_client():
    from app.main import app
    from app.core.auth import get_parent_session, get_signed_in_uid
    app.dependency_overrides[get_parent_session] = lambda: TEST_UID
    app.dependency_overrides[get_signed_in_uid] = lambda: TEST_UID
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _parent_row():
    return {"uid": TEST_UID, "email": "parent@example.com", "display_name": "Parent",
            "age_group_flag": "adult", "account_status": "active", "jurisdiction": "US"}


def _create_under_13(client):
    with (
        patch("app.api.v1.endpoints.family.get_db") as mock_get_db,
        patch("app.api.v1.endpoints.family.settings.ENABLE_MANAGED_CHILDREN", True),
        patch("app.services.profile_service.has_pin", return_value=True),
        patch("app.services.profile_service.new_profile_uid", return_value=CHILD_UID),
        patch("app.api.v1.endpoints.family.asyncio.ensure_future"),
        patch("app.api.v1.endpoints.family.schedule_email_plus_followup") as followup,
    ):
        mock_cur = _mock_db(mock_get_db, [_parent_row(), {"n": 0}, None])
        resp = client.post("/api/v1/family/children", json={
            "display_name": "Kid", "birth_year": CURRENT_YEAR - 9, "birth_month": 1,
        })
    call = next(c for c in mock_cur.execute.call_args_list
                if "INSERT INTO child_settings" in str(c[0][0]))
    return resp, call[0][1], followup


def test_profile_created_while_testing_keeps_card_tier_and_is_marked(testing_mode, family_client):
    resp, settings_args, followup = _create_under_13(family_client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["account_status"] == "active"          # testing goes on as today
    assert body["verification_required"] is False      # nobody is asked to verify yet
    assert body["verification_waived"] is True
    assert body["verification_tier"] == "card"
    assert settings_args == (CHILD_UID, False, "card", True)  # (uid, chat, tier, waived)
    # The bug this closes: the email-plus follow-up used to mark these 'verified'.
    followup.assert_not_called()


def test_profile_created_after_launch_needs_card(launched, family_client):
    resp, settings_args, _ = _create_under_13(family_client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["account_status"] == "parental_consent_pending"
    assert body["verification_required"] is True
    assert settings_args == (CHILD_UID, False, "card", False)


def test_card_confirmation_records_method_and_verifier(launched, family_client):
    session = MagicMock(client_reference_id=TEST_UID, status="complete",
                        metadata={"purpose": "consent_verification", "child_uid": CHILD_UID})
    with (
        patch("app.api.v1.endpoints.family.get_db") as mock_get_db,
        patch("app.api.v1.endpoints.family.verify_parent_of"),
        patch("app.api.v1.endpoints.family.invalidate_status_cache"),
        patch("app.api.v1.endpoints.family.settings.STRIPE_SECRET_KEY", "sk_test"),
        patch("stripe.checkout.Session.retrieve", return_value=session),
    ):
        mock_cur = _mock_db(mock_get_db, [_parent_row(), {"jurisdiction": "US"}])
        resp = family_client.post(f"/api/v1/family/children/{CHILD_UID}/verify/card/confirm",
                                  json={"session_id": "cs_test"})
    assert resp.status_code == 200, resp.text
    call = next(c for c in mock_cur.execute.call_args_list
                if "verification_status = 'verified'" in str(c[0][0]))
    assert "verified_method" in call[0][0] and "restricted_at = NULL" in call[0][0]
    assert call[0][1] == ("card", TEST_UID, CHILD_UID)


def test_profile_picker_hides_skipped_verification_while_testing(testing_mode, family_client):
    rows = [{"uid": CHILD_UID, "display_name": "Kid", "avatar": "fox", "age_group": "child",
             "account_status": "active", "paused": False, "onboarding_done": True,
             "chat_enabled": False, "stored_features": None,
             "verification_required": True, "verification_waived": True}]
    with (
        patch("app.api.v1.endpoints.family.get_db") as mock_get_db,
        patch("app.services.profile_service.has_pin", return_value=True),
    ):
        _mock_db(mock_get_db, {"uid": TEST_UID, "display_name": "Parent", "photo_url": None,
                               "avatar": None, "profile_type": "account"}, rows)
        resp = family_client.get("/api/v1/family/profiles")
    assert resp.status_code == 200, resp.text
    profile = next(p for p in resp.json()["profiles"] if p["uid"] == CHILD_UID)
    assert profile["verification_required"] is False
    assert "verification_waived" not in profile


# ── Nightly lifecycle ─────────────────────────────────────────────────────────

def _waived_row(**overrides):
    row = {
        "uid": CHILD_UID, "verification_tier": "card", "verification_status": "unverified",
        "verification_waived_at": datetime.now(timezone.utc) - timedelta(days=40),
        "restricted_at": None, "jurisdiction": "IN", "parent_uid": "parent-1",
    }
    row.update(overrides)
    return row


async def _run_job(rows, **settings_overrides):
    from app.core.config import settings
    from app.services import scheduler
    with (
        patch("app.core.database.get_db") as mock_get_db,
        patch("app.services.account_service.delete_user_account") as delete,
        patch("app.services.firebase_admin.purge_login", new=AsyncMock()) as purge,
        patch("app.core.auth.invalidate_status_cache") as invalidate,
        patch.multiple(settings, **settings_overrides),
    ):
        mock_cur = _mock_db(mock_get_db, None, rows)
        await scheduler._lifecycle_unverified_waived()
    return mock_cur, delete, purge, invalidate


async def test_job_does_nothing_while_testing():
    mock_cur, delete, _, invalidate = await _run_job(
        [_waived_row()], CARD_VERIFICATION_REQUIRED=False)
    mock_cur.execute.assert_not_called()
    delete.assert_not_called()
    invalidate.assert_not_called()


async def test_job_starts_restriction_clock_once_after_launch():
    mock_cur, delete, _, invalidate = await _run_job(
        [_waived_row()], CARD_VERIFICATION_REQUIRED=True)
    executed = [str(c[0][0]) for c in mock_cur.execute.call_args_list]
    assert any("SET restricted_at = now()" in q for q in executed)
    assert any("INSERT INTO consent_events" in q for q in executed)
    invalidate.assert_called_once_with(CHILD_UID)
    delete.assert_not_called()


async def test_job_keeps_expired_profile_while_expiry_disabled():
    old = datetime.now(timezone.utc) - timedelta(days=20)
    _, delete, _, _ = await _run_job(
        [_waived_row(restricted_at=old)],
        CARD_VERIFICATION_REQUIRED=True, RESTRICTED_PROFILE_EXPIRY_ENABLED=False)
    delete.assert_not_called()


async def test_job_deletes_after_expiry_when_enabled():
    old = datetime.now(timezone.utc) - timedelta(days=15)
    _, delete, purge, _ = await _run_job(
        [_waived_row(restricted_at=old)],
        CARD_VERIFICATION_REQUIRED=True, RESTRICTED_PROFILE_EXPIRY_ENABLED=True,
        RESTRICTED_PROFILE_EXPIRY_DAYS=14)
    delete.assert_called_once()
    assert delete.call_args[0][0] == CHILD_UID
    assert delete.call_args.kwargs["consent_event"]["details"]["trigger"] == \
        "verification_never_completed"
    purge.assert_awaited_once_with(CHILD_UID)


async def test_job_does_not_delete_before_expiry():
    recent = datetime.now(timezone.utc) - timedelta(days=3)
    _, delete, _, _ = await _run_job(
        [_waived_row(restricted_at=recent)],
        CARD_VERIFICATION_REQUIRED=True, RESTRICTED_PROFILE_EXPIRY_ENABLED=True)
    delete.assert_not_called()
