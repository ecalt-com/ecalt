"""EVE blueprint G-01: card-verification production guard, consent state,
restricted mode and expiry for profiles whose card step was waived.

Acceptance test (blueprint 15.2): with production settings and verification
off, the app refuses to start unless the test allowlist is set. A minor profile
created while it is off is marked unverified and is blocked from AI features
until verified.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from tests.conftest import TEST_UID

CHILD_UID = "prof_g01child"
CURRENT_YEAR = datetime.now().year


@pytest.fixture
def prod_settings(monkeypatch):
    """Production settings with card verification switched off."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "CARD_VERIFICATION_REQUIRED", False)
    monkeypatch.setattr(settings, "CARD_VERIFICATION_TEST_ACCOUNTS", "")
    monkeypatch.setattr(settings, "NOTIFICATION_SIGNING_SECRET", "test-secret")
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", False)
    return settings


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


# ── Startup guard ─────────────────────────────────────────────────────────────

def test_guard_refuses_production_with_verification_off_and_no_allowlist(prod_settings):
    from app.core.jurisdiction import check_card_verification_guard
    with pytest.raises(RuntimeError, match="CARD_VERIFICATION_TEST_ACCOUNTS"):
        check_card_verification_guard()


def test_guard_allows_production_with_allowlist(prod_settings, monkeypatch):
    from app.core.jurisdiction import check_card_verification_guard
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", "uid-a, uid-b")
    check_card_verification_guard()


def test_guard_allows_production_with_verification_on(prod_settings, monkeypatch):
    from app.core.jurisdiction import check_card_verification_guard
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_REQUIRED", True)
    check_card_verification_guard()


def test_guard_ignores_non_production(prod_settings, monkeypatch):
    from app.core.jurisdiction import check_card_verification_guard
    monkeypatch.setattr(prod_settings, "ENVIRONMENT", "development")
    check_card_verification_guard()


def test_app_refuses_to_start_in_production_with_verification_off(prod_settings):
    from app.main import app
    with pytest.raises(RuntimeError, match="CARD_VERIFICATION_REQUIRED"):
        with TestClient(app):
            pass


def test_app_starts_in_production_with_allowlist(prod_settings, monkeypatch):
    from app.main import app
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", TEST_UID)
    with TestClient(app) as c:
        assert c.get("/api/v1/health").status_code in (200, 503)


# ── Who the waiver covers ─────────────────────────────────────────────────────

def test_waiver_off_when_verification_required(prod_settings, monkeypatch):
    from app.core.jurisdiction import card_verification_waived
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_REQUIRED", True)
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", TEST_UID)
    assert not card_verification_waived(TEST_UID)


def test_waiver_covers_only_allowlisted_parents_in_production(prod_settings, monkeypatch):
    from app.core.jurisdiction import (
        card_verification_waived, is_card_verification_test_account,
    )
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", f" {TEST_UID} ,other")
    assert card_verification_waived(TEST_UID)
    assert is_card_verification_test_account(TEST_UID)
    assert not card_verification_waived("real-parent")
    assert not card_verification_waived(None)  # anonymous email link
    assert not is_card_verification_test_account("real-parent")


def test_waiver_covers_everyone_outside_production(prod_settings, monkeypatch):
    from app.core.jurisdiction import (
        card_verification_waived, is_card_verification_test_account,
    )
    monkeypatch.setattr(prod_settings, "ENVIRONMENT", "development")
    assert card_verification_waived("anyone")
    assert card_verification_waived(None)
    assert not is_card_verification_test_account("anyone")  # tagging is production-only


@pytest.mark.parametrize("tier,status,waived_at,parent,expected", [
    ("card", "unverified", "2026-12-01", "real-parent", True),
    ("card", "pending", "2026-12-01", "real-parent", True),
    ("card", "verified", "2026-12-01", "real-parent", False),   # verified ends it
    ("card", "unverified", None, "real-parent", False),         # never waived
    ("email_plus", "unverified", "2026-12-01", "real-parent", False),
    ("card", "unverified", "2026-12-01", TEST_UID, False),      # waiver still applies
])
def test_restricted_for_verification(prod_settings, monkeypatch,
                                     tier, status, waived_at, parent, expected):
    from app.core.jurisdiction import restricted_for_verification
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", TEST_UID)
    assert restricted_for_verification(tier, status, waived_at, parent) is expected


# ── Request path: restricted profiles are blocked ─────────────────────────────

def _status_row(**overrides):
    row = {
        "account_status": "active", "paused": False,
        "verification_tier": "card", "verification_status": "unverified",
        "verification_waived_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "parent_uid": "real-parent",
    }
    row.update(overrides)
    return row


def test_waived_unverified_profile_blocked_once_waiver_ends(prod_settings, monkeypatch):
    from app.core import auth
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_REQUIRED", True)
    auth._status_cache.pop(CHILD_UID, None)
    with patch("app.core.database.get_db") as mock_get_db:
        _mock_db(mock_get_db, _status_row())
        with pytest.raises(HTTPException) as exc:
            auth.assert_account_active(CHILD_UID)
    auth._status_cache.pop(CHILD_UID, None)
    assert exc.value.status_code == 403
    assert exc.value.detail["error"] == "consent_pending"
    assert exc.value.detail["reason"] == "verification_required"


def test_waived_profile_of_test_account_still_usable(prod_settings, monkeypatch):
    from app.core import auth
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", TEST_UID)
    auth._status_cache.pop(CHILD_UID, None)
    with patch("app.core.database.get_db") as mock_get_db:
        _mock_db(mock_get_db, _status_row(parent_uid=TEST_UID))
        auth.assert_account_active(CHILD_UID)
    auth._status_cache.pop(CHILD_UID, None)


def test_verified_profile_not_blocked(prod_settings, monkeypatch):
    from app.core import auth
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_REQUIRED", True)
    auth._status_cache.pop(CHILD_UID, None)
    with patch("app.core.database.get_db") as mock_get_db:
        _mock_db(mock_get_db, _status_row(verification_status="verified"))
        auth.assert_account_active(CHILD_UID)
    auth._status_cache.pop(CHILD_UID, None)


def test_ordinary_account_unaffected(prod_settings, monkeypatch):
    from app.core import auth
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_REQUIRED", True)
    auth._status_cache.pop("adult-uid", None)
    with patch("app.core.database.get_db") as mock_get_db:
        _mock_db(mock_get_db, {"account_status": "active", "paused": False,
                               "verification_tier": None, "verification_status": None,
                               "verification_waived_at": None, "parent_uid": None})
        auth.assert_account_active("adult-uid")
    auth._status_cache.pop("adult-uid", None)


# ── Profile creation while verification is off ────────────────────────────────

@contextmanager
def _family_client():
    """Start the app only after a test has set its settings (the startup guard reads them)."""
    from app.main import app
    from app.core.auth import (
        get_active_account_holder, get_active_user, get_optional_user,
        get_parent_session, get_required_user, get_signed_in_uid,
    )
    for dep in (get_required_user, get_optional_user, get_active_user,
                get_signed_in_uid, get_parent_session, get_active_account_holder):
        app.dependency_overrides[dep] = lambda: TEST_UID
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def family_client():
    with _family_client() as c:
        yield c


def _parent_row():
    return {"uid": TEST_UID, "email": "parent@example.com", "display_name": "Parent",
            "age_group_flag": "adult", "account_status": "active", "jurisdiction": "US"}


def _create_under_13(family_client, mock_get_db):
    with (
        patch("app.api.v1.endpoints.family.settings.ENABLE_MANAGED_CHILDREN", True),
        patch("app.services.profile_service.has_pin", return_value=True),
        patch("app.services.profile_service.new_profile_uid", return_value=CHILD_UID),
        patch("app.api.v1.endpoints.family.asyncio.ensure_future"),
        patch("app.api.v1.endpoints.family.schedule_email_plus_followup") as followup,
    ):
        mock_cur = _mock_db(mock_get_db, [_parent_row(), {"n": 0}, None])
        resp = family_client.post("/api/v1/family/children", json={
            "display_name": "Kid", "birth_year": CURRENT_YEAR - 9, "birth_month": 1,
        })
    return resp, mock_cur, followup


def _child_settings_args(mock_cur):
    call = next(c for c in mock_cur.execute.call_args_list
                if "INSERT INTO child_settings" in str(c[0][0]))
    return call[0][1]


def test_profile_created_while_waived_keeps_card_tier_and_is_marked(monkeypatch):
    """Outside production with verification off: usable for testing, but stored
    as card tier, unverified and waived, with no email-plus shortcut."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "CARD_VERIFICATION_REQUIRED", False)
    from app.main import app
    from app.core.auth import get_parent_session
    app.dependency_overrides[get_parent_session] = lambda: TEST_UID
    try:
        with TestClient(app, raise_server_exceptions=False) as c, \
                patch("app.api.v1.endpoints.family.get_db") as mock_get_db:
            resp, mock_cur, followup = _create_under_13(c, mock_get_db)
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["verification_tier"] == "card"
    assert body["verification_required"] is True
    assert body["verification_waived"] is True
    assert body["account_status"] == "active"
    # (child_uid, chat_enabled, tier, waived, test_account)
    assert _child_settings_args(mock_cur) == (CHILD_UID, False, "card", True, False)
    # The bug this closes: the email-plus follow-up used to mark these 'verified'.
    followup.assert_not_called()


def test_production_test_account_profile_is_tagged(prod_settings, monkeypatch):
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", TEST_UID)
    with _family_client() as c, patch("app.api.v1.endpoints.family.get_db") as mock_get_db:
        resp, mock_cur, _ = _create_under_13(c, mock_get_db)
    assert resp.status_code == 201, resp.text
    assert resp.json()["account_status"] == "active"
    assert _child_settings_args(mock_cur) == (CHILD_UID, False, "card", True, True)


def test_production_real_parent_gets_no_waiver(prod_settings, monkeypatch):
    """Verification off in production, parent not on the allowlist: the card
    step is required exactly as if verification were on."""
    monkeypatch.setattr(prod_settings, "CARD_VERIFICATION_TEST_ACCOUNTS", "someone-else")
    with _family_client() as c, patch("app.api.v1.endpoints.family.get_db") as mock_get_db:
        resp, mock_cur, _ = _create_under_13(c, mock_get_db)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["account_status"] == "parental_consent_pending"
    assert body["verification_waived"] is False
    assert _child_settings_args(mock_cur) == (CHILD_UID, False, "card", False, False)


def test_card_confirmation_records_method_and_verifier(family_client):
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


# ── Nightly lifecycle: restrict, expire, purge ────────────────────────────────

def _waived_row(**overrides):
    now = datetime.now(timezone.utc)
    row = {
        "uid": CHILD_UID, "verification_tier": "card", "verification_status": "unverified",
        "verification_waived_at": now - timedelta(days=40), "restricted_at": None,
        "test_account": False, "jurisdiction": "IN", "created_at": now - timedelta(days=40),
        "parent_uid": "real-parent",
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


async def test_job_starts_restriction_clock_once():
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


async def test_job_leaves_profiles_the_waiver_still_covers():
    mock_cur, delete, _, invalidate = await _run_job(
        [_waived_row(parent_uid=TEST_UID, created_at=datetime.now(timezone.utc))],
        ENVIRONMENT="production", CARD_VERIFICATION_REQUIRED=False,
        CARD_VERIFICATION_TEST_ACCOUNTS=TEST_UID)
    executed = [str(c[0][0]) for c in mock_cur.execute.call_args_list]
    assert not any("restricted_at = now()" in q for q in executed)
    delete.assert_not_called()
    invalidate.assert_not_called()


async def test_job_purges_old_test_account_profiles():
    _, delete, _, _ = await _run_job(
        [_waived_row(test_account=True, parent_uid=TEST_UID)],
        ENVIRONMENT="production", CARD_VERIFICATION_REQUIRED=False,
        CARD_VERIFICATION_TEST_ACCOUNTS=TEST_UID, TEST_PROFILE_PURGE_DAYS=30)
    delete.assert_called_once()
    assert delete.call_args.kwargs["consent_event"]["details"]["trigger"] == "test_account_purge"


async def test_job_keeps_recent_test_account_profiles():
    _, delete, _, _ = await _run_job(
        [_waived_row(test_account=True, parent_uid=TEST_UID,
                     created_at=datetime.now(timezone.utc) - timedelta(days=2))],
        ENVIRONMENT="production", CARD_VERIFICATION_REQUIRED=False,
        CARD_VERIFICATION_TEST_ACCOUNTS=TEST_UID, TEST_PROFILE_PURGE_DAYS=30)
    delete.assert_not_called()
