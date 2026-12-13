"""Hotfix H (plans/global-payments/README.md §1).

- /subscriptions/razorpay/verify grants the plan written in the order or
  subscription notes by our server, never the plan the browser sends.
- Both Razorpay flows require a captured payment, fetched from Razorpay.
- An unknown Stripe price grants nothing (no fallback to 'individual').
- A bad webhook signature answers 401.
"""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import razorpay_service
from app.services.razorpay_service import PurchaseVerificationError, resolve_verified_plan

UID = "uid_parent_1"


def _client(payment: dict, order: dict | None = None, subscription: dict | None = None):
    c = MagicMock()
    c.payment.fetch.return_value = payment
    c.order.fetch.return_value = order or {}
    c.subscription.fetch.return_value = subscription or {}
    return c


def _order(plan="student", uid=UID, amount=19900):
    return {"id": "order_1", "amount": amount, "currency": "INR", "notes": {"uid": uid, "plan_id": plan}}


def _payment(status="captured", order_id="order_1", amount=19900, currency="INR"):
    return {"id": "pay_1", "status": status, "order_id": order_id, "amount": amount, "currency": currency}


# ── resolve_verified_plan ─────────────────────────────────────────────────────

class TestResolveVerifiedPlan:
    def test_order_flow_returns_plan_from_order_notes(self):
        with patch.object(razorpay_service, "get_razorpay_client", return_value=_client(_payment(), _order())):
            assert resolve_verified_plan(UID, "pay_1", order_id="order_1") == "student"

    def test_subscription_flow_returns_plan_from_subscription_notes(self):
        sub = {"id": "sub_1", "notes": {"uid": UID, "plan_id": "family"}}
        client = _client(_payment(order_id=None), subscription=sub)
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client):
            assert resolve_verified_plan(UID, "pay_1", subscription_id="sub_1") == "family"
        client.order.fetch.assert_not_called()

    @pytest.mark.parametrize("flow", ["order", "subscription"])
    def test_uncaptured_payment_is_refused(self, flow):
        sub = {"notes": {"uid": UID, "plan_id": "family"}}
        client = _client(_payment(status="authorized"), _order(), sub)
        kwargs = {"order_id": "order_1"} if flow == "order" else {"subscription_id": "sub_1"}
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client), \
             patch.object(razorpay_service.time, "sleep"):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", **kwargs)
        assert e.value.status == 402

    def test_waits_for_auto_capture_after_authorized(self):
        client = _client(_payment(), _order())
        client.payment.fetch.side_effect = [_payment(status="authorized"), _payment(status="authorized"), _payment()]
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client), \
             patch.object(razorpay_service.time, "sleep") as sleep:
            assert resolve_verified_plan(UID, "pay_1", order_id="order_1") == "student"
        assert sleep.call_count == 2

    def test_gives_up_if_capture_never_lands(self):
        client = _client(_payment(status="authorized"), _order())
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client), \
             patch.object(razorpay_service.time, "sleep"):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 402

    def test_payment_for_another_order_is_refused(self):
        client = _client(_payment(order_id="order_other"), _order())
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 400

    def test_amount_mismatch_is_refused(self):
        client = _client(_payment(amount=100), _order(amount=19900))
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 400

    def test_purchase_made_by_another_account_is_refused(self):
        client = _client(_payment(), _order(uid="someone_else"))
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 403

    def test_missing_plan_note_is_refused(self):
        order = {"amount": 19900, "currency": "INR", "notes": {"uid": UID}}
        with patch.object(razorpay_service, "get_razorpay_client", return_value=_client(_payment(), order)):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 400

    def test_razorpay_unreachable_is_503(self):
        client = MagicMock()
        client.payment.fetch.side_effect = RuntimeError("timeout")
        with patch.object(razorpay_service, "get_razorpay_client", return_value=client):
            with pytest.raises(PurchaseVerificationError) as e:
                resolve_verified_plan(UID, "pay_1", order_id="order_1")
        assert e.value.status == 503


# ── /subscriptions/razorpay/verify ────────────────────────────────────────────

def _db_no_replay():
    @contextmanager
    def _get_db():
        cur = MagicMock()
        cur.fetchone.return_value = None
        cur.__enter__ = lambda s: cur
        cur.__exit__ = MagicMock(return_value=False)
        conn = MagicMock()
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: conn
        conn.__exit__ = MagicMock(return_value=False)
        yield conn
    return _get_db


@pytest.fixture
def parent_client():
    from app.main import app
    from app.core.auth import get_account_holder

    saved = dict(app.dependency_overrides)
    app.dependency_overrides[get_account_holder] = lambda: UID
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


class TestVerifyEndpoint:
    def _post(self, client, body):
        return client.post("/api/v1/subscriptions/razorpay/verify", json=body)

    def test_grants_purchased_plan_not_claimed_plan(self, parent_client):
        body = {
            "razorpay_order_id": "order_1",
            "razorpay_payment_id": "pay_1",
            "razorpay_signature": "sig",
            "plan_id": "family",  # tampered: the order was for 'student'
        }
        with patch("app.api.v1.endpoints.subscriptions.get_db", _db_no_replay()), \
             patch.object(razorpay_service, "verify_razorpay_signature", return_value=True), \
             patch.object(razorpay_service, "get_razorpay_client", return_value=_client(_payment(), _order())), \
             patch("app.api.v1.endpoints.subscriptions.upsert_subscription_from_stripe") as upsert:
            r = self._post(parent_client, body)
        assert r.status_code == 200, r.text
        assert upsert.call_args.kwargs["plan_id"] == "student"

    def test_plan_id_is_optional(self, parent_client):
        body = {"razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1", "razorpay_signature": "sig"}
        with patch("app.api.v1.endpoints.subscriptions.get_db", _db_no_replay()), \
             patch.object(razorpay_service, "verify_razorpay_signature", return_value=True), \
             patch.object(razorpay_service, "get_razorpay_client", return_value=_client(_payment(), _order())), \
             patch("app.api.v1.endpoints.subscriptions.upsert_subscription_from_stripe") as upsert:
            r = self._post(parent_client, body)
        assert r.status_code == 200, r.text
        assert upsert.call_args.kwargs["plan_id"] == "student"

    def test_subscription_flow_without_capture_grants_nothing(self, parent_client):
        body = {
            "razorpay_subscription_id": "sub_1",
            "razorpay_payment_id": "pay_1",
            "razorpay_signature": "sig",
            "plan_id": "family",
        }
        sub = {"notes": {"uid": UID, "plan_id": "family"}}
        client = _client(_payment(status="failed", order_id=None), subscription=sub)
        with patch("app.api.v1.endpoints.subscriptions.get_db", _db_no_replay()), \
             patch.object(razorpay_service, "verify_razorpay_signature", return_value=True), \
             patch.object(razorpay_service, "get_razorpay_client", return_value=client), \
             patch("app.api.v1.endpoints.subscriptions.upsert_subscription_from_stripe") as upsert:
            r = self._post(parent_client, body)
        assert r.status_code == 402
        upsert.assert_not_called()


# ── webhooks: bad signature → 401 ─────────────────────────────────────────────

class TestWebhookSignature:
    @pytest.fixture
    def anon(self):
        from app.main import app
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c

    def test_razorpay_bad_signature_is_401(self, anon):
        with patch("app.api.v1.endpoints.subscriptions.settings") as s:
            s.RAZORPAY_WEBHOOK_SECRET = "whsec"
            r = anon.post(
                "/api/v1/subscriptions/razorpay/webhook",
                content=b'{"event":"payment.captured"}',
                headers={"x-razorpay-signature": "bad"},
            )
        assert r.status_code == 401

    def test_stripe_bad_signature_is_401(self, anon):
        with patch("app.api.v1.endpoints.subscriptions.settings") as s:
            s.STRIPE_SECRET_KEY = "sk_test_x"
            s.STRIPE_WEBHOOK_SECRET = "whsec_x"
            r = anon.post(
                "/api/v1/subscriptions/webhook",
                content=b"{}",
                headers={"stripe-signature": "t=1,v1=bad"},
            )
        assert r.status_code == 401


# ── unknown Stripe price ──────────────────────────────────────────────────────

class TestStripePriceToPlan:
    def _db(self, row):
        @contextmanager
        def _get_db():
            cur = MagicMock()
            cur.fetchone.return_value = row
            cur.__enter__ = lambda s: cur
            cur.__exit__ = MagicMock(return_value=False)
            conn = MagicMock()
            conn.cursor.return_value = cur
            conn.__enter__ = lambda s: conn
            conn.__exit__ = MagicMock(return_value=False)
            yield conn
        return _get_db

    def test_unknown_price_returns_none(self):
        from app.api.v1.endpoints import subscriptions as ep
        with patch.object(ep, "get_db", self._db(None)):
            assert ep._stripe_price_to_plan("price_unknown") is None

    def test_known_price_maps_to_plan(self):
        from app.api.v1.endpoints import subscriptions as ep
        with patch.object(ep, "get_db", self._db({"plan_id": "family"})):
            assert ep._stripe_price_to_plan("price_family") == "family"

    def test_db_error_propagates_instead_of_guessing(self):
        from app.api.v1.endpoints import subscriptions as ep

        @contextmanager
        def broken():
            raise RuntimeError("db down")
            yield  # pragma: no cover

        with patch.object(ep, "get_db", broken):
            with pytest.raises(RuntimeError):
                ep._stripe_price_to_plan("price_x")
