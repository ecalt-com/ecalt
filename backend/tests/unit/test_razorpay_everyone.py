"""Razorpay for every customer (plans/global-payments/README.md, decision D1b).

PAYMENT_GATEWAY=razorpay sends every checkout and the parental card check to
Razorpay: INR in India, USD elsewhere. The country comes from one lookup
(core/geo.py) shared with /geo/country, so the currency shown is the one charged.
"""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core import geo
from app.services import razorpay_service, tax_invoice_service
from app.services.razorpay_service import CARD_CHECK_PURPOSE, PurchaseVerificationError
from tests.conftest import TEST_UID

CHILD = "prof_child_1"


# ── helpers ──────────────────────────────────────────────────────────────────

def _req(headers=None, ip="8.8.8.8"):
    r = MagicMock()
    r.headers = headers or {}
    r.client = MagicMock(host=ip)
    return r


def _mock_db(fetchone=None):
    cur = MagicMock()
    cur.__enter__ = lambda s: cur
    cur.__exit__ = MagicMock(return_value=False)
    if isinstance(fetchone, list):
        cur.fetchone.side_effect = fetchone
    else:
        cur.fetchone.return_value = fetchone
    conn = MagicMock()
    conn.__enter__ = lambda s: conn
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur

    @contextmanager
    def _get_db():
        yield conn
    return _get_db, cur


PLAN_ROW = {
    "stripe_price_id": "price_1", "base_price_cents": 1000, "base_price_inr_paise": 69900,
    "razorpay_plan_id": "plan_inr", "razorpay_plan_id_usd": "plan_usd",
}


@pytest.fixture
def client():
    from app.main import app
    from app.core.auth import get_parent_session, get_unlocked_account_holder
    from app.core.limiter import limiter
    limiter.reset()
    app.dependency_overrides[get_unlocked_account_holder] = lambda: TEST_UID
    app.dependency_overrides[get_parent_session] = lambda: TEST_UID
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# ── core/geo.py ──────────────────────────────────────────────────────────────

class TestDetectCountry:
    def setup_method(self):
        geo._CACHE.clear()

    def test_client_sent_cloudflare_header_is_ignored(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"countryCode": "IN"}
        with patch.object(geo, "client_ip", return_value="8.8.4.4"), \
             patch.object(geo.httpx, "get", return_value=resp):
            assert geo.detect_country(_req({"cf-ipcountry": "US"})) == "IN"

    @pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.4", "192.168.1.2", "unknown", "", "testclient"])
    def test_private_or_garbage_ip_uses_default(self, ip):
        with patch.object(geo, "client_ip", return_value=ip), patch.object(geo.httpx, "get") as get, \
             patch.object(geo.settings, "GEO_DEFAULT_COUNTRY", "IN"):
            assert geo.detect_country(_req()) == "IN"
        get.assert_not_called()

    def test_public_ip_is_looked_up_and_cached(self):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"countryCode": "us"}
        with patch.object(geo, "client_ip", return_value="8.8.8.8"), \
             patch.object(geo.httpx, "get", return_value=resp) as get:
            assert geo.detect_country(_req()) == "US"
            assert geo.detect_country(_req()) == "US"
        assert get.call_count == 1

    def test_lookup_failure_uses_default(self):
        with patch.object(geo, "client_ip", return_value="8.8.8.8"), \
             patch.object(geo.httpx, "get", side_effect=TimeoutError), \
             patch.object(geo.settings, "GEO_DEFAULT_COUNTRY", "IN"):
            assert geo.detect_country(_req()) == "IN"

    def test_geo_endpoint_uses_same_lookup(self, client):
        async def fake(_request):
            return "DE"
        with patch("app.api.v1.endpoints.geo.detect_country_async", fake):
            assert client.get("/api/v1/geo/country").json() == {"country": "DE"}


# ── checkout routing ─────────────────────────────────────────────────────────

def _checkout(client, country, gateway, row=PLAN_ROW):
    get_db, _ = _mock_db(row)
    sub = {"id": "sub_x"}
    order = {"id": "order_x", "amount": 1000, "currency": "USD"}
    with patch("app.api.v1.endpoints.subscriptions.get_db", get_db), \
         patch("app.core.geo.detect_country", return_value=country), \
         patch.object(razorpay_service.settings, "PAYMENT_GATEWAY", gateway), \
         patch.object(razorpay_service.settings, "RAZORPAY_KEY_ID", "rzp_test_x"), \
         patch.object(razorpay_service, "create_razorpay_subscription", return_value=sub) as mk_sub, \
         patch.object(razorpay_service, "create_razorpay_order", return_value=order) as mk_order, \
         patch("app.api.v1.endpoints.subscriptions._stripe_checkout",
               return_value={"gateway": "stripe", "checkout_url": "https://checkout.stripe.com/x"}) as mk_stripe:
        resp = client.post("/api/v1/subscriptions/checkout", json={"plan_id": "individual"})
    return resp, mk_sub, mk_order, mk_stripe


class TestCheckoutRouting:
    def test_india_pays_inr_on_razorpay(self, client):
        resp, mk_sub, _, mk_stripe = _checkout(client, "IN", "auto")
        assert resp.status_code == 200
        body = resp.json()
        assert body["gateway"] == "razorpay" and body["currency"] == "INR" and body["amount"] == 69900
        assert mk_sub.call_args.args[0] == "plan_inr"
        mk_stripe.assert_not_called()

    def test_abroad_uses_stripe_in_auto_mode(self, client):
        resp, mk_sub, _, mk_stripe = _checkout(client, "US", "auto")
        assert resp.json()["gateway"] == "stripe"
        mk_stripe.assert_called_once()
        mk_sub.assert_not_called()

    def test_abroad_pays_usd_on_razorpay_when_razorpay_for_everyone(self, client):
        resp, mk_sub, _, mk_stripe = _checkout(client, "US", "razorpay")
        body = resp.json()
        assert body["gateway"] == "razorpay" and body["currency"] == "USD" and body["amount"] == 1000
        assert body["checkout_type"] == "subscription"
        assert mk_sub.call_args.args[0] == "plan_usd"
        mk_stripe.assert_not_called()

    def test_usd_falls_back_to_one_time_order_without_usd_plan(self, client):
        row = dict(PLAN_ROW, razorpay_plan_id_usd=None)
        resp, mk_sub, mk_order, _ = _checkout(client, "GB", "razorpay", row)
        body = resp.json()
        assert body["checkout_type"] == "order" and body["currency"] == "USD"
        assert mk_order.call_args.args == (1000, "individual", TEST_UID, "USD")
        mk_sub.assert_not_called()

    def test_usd_without_usd_price_is_unavailable(self, client):
        row = dict(PLAN_ROW, base_price_cents=0)
        resp, *_ = _checkout(client, "US", "razorpay", row)
        assert resp.status_code == 503

    def test_india_still_inr_when_razorpay_for_everyone(self, client):
        resp, mk_sub, *_ = _checkout(client, "IN", "razorpay")
        assert resp.json()["currency"] == "INR"
        assert mk_sub.call_args.args[0] == "plan_inr"

    @pytest.mark.parametrize("gateway,expected", [("auto", "auto"), ("razorpay", "razorpay"),
                                                  ("RAZORPAY", "razorpay"), ("", "auto")])
    def test_config_reports_gateway(self, client, gateway, expected):
        with patch.object(razorpay_service.settings, "PAYMENT_GATEWAY", gateway):
            assert client.get("/api/v1/subscriptions/config").json()["payment_gateway"] == expected


# ── Razorpay service: USD plans and orders ───────────────────────────────────

def test_provision_plan_in_usd():
    c = MagicMock()
    c.plan.create.return_value = {"id": "plan_usd_1"}
    with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
        assert razorpay_service.provision_razorpay_plan("individual", "Individual", 1000, currency="USD") == "plan_usd_1"
    item = c.plan.create.call_args.args[0]["item"]
    assert item["currency"] == "USD" and item["amount"] == 1000


def test_order_in_usd():
    c = MagicMock()
    c.order.create.return_value = {"id": "order_1"}
    with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
        razorpay_service.create_razorpay_order(1000, "individual", TEST_UID, "USD")
    assert c.order.create.call_args.args[0]["currency"] == "USD"


@pytest.mark.parametrize("country,currency,amount", [("IN", "INR", 100), ("US", "USD", 100), ("", "USD", 100)])
def test_card_check_order(country, currency, amount):
    c = MagicMock()
    c.order.create.return_value = {"id": "order_v"}
    with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
        razorpay_service.create_card_check_order(TEST_UID, CHILD, country)
    payload = c.order.create.call_args.args[0]
    assert payload["currency"] == currency and payload["amount"] == amount
    assert payload["notes"] == {"uid": TEST_UID, "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE}
    assert "plan_id" not in payload["notes"]


# ── confirm_card_check ───────────────────────────────────────────────────────

def _check_client(status="captured", order_notes=None, order_id="order_v"):
    c = MagicMock()
    c.payment.fetch.return_value = {"id": "pay_v", "status": status, "order_id": order_id,
                                    "amount": 100, "currency": "INR", "card": {"country": "IN"}}
    c.order.fetch.return_value = {"id": "order_v", "notes": order_notes if order_notes is not None else
                                  {"uid": TEST_UID, "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE}}
    c.payment.refund.return_value = {"id": "rfnd_1"}
    return c


class TestConfirmCardCheck:
    def test_captured_is_refunded(self):
        c = _check_client()
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            out = razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert out["refund_id"] == "rfnd_1" and out["card_country"] == "IN"
        assert c.payment.refund.call_args.args[0] == "pay_v"
        assert c.payment.refund.call_args.args[1]["amount"] == 100

    def test_already_refunded_is_accepted_without_second_refund(self):
        c = _check_client(status="refunded")
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            out = razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert out["refund_id"] is None
        c.payment.refund.assert_not_called()

    def test_refund_failure_still_confirms(self):
        c = _check_client()
        c.payment.refund.side_effect = RuntimeError("down")
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            out = razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert out["refund_id"] is None

    @pytest.mark.parametrize("notes", [
        {"uid": "someone_else", "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE},
        {"uid": TEST_UID, "child_uid": "prof_other", "purpose": CARD_CHECK_PURPOSE},
        {"uid": TEST_UID, "plan_id": "family"},  # a plan purchase is not a card check
    ])
    def test_someone_elses_order_is_refused(self, notes):
        c = _check_client(order_notes=notes)
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            with pytest.raises(PurchaseVerificationError) as e:
                razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert e.value.status == 403
        c.payment.refund.assert_not_called()

    def test_payment_for_other_order_is_refused(self):
        c = _check_client(order_id="order_other")
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            with pytest.raises(PurchaseVerificationError) as e:
                razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert e.value.status == 400

    def test_uncaptured_is_refused(self):
        c = _check_client(status="failed")
        with patch.object(razorpay_service, "get_razorpay_client", return_value=c):
            with pytest.raises(PurchaseVerificationError) as e:
                razorpay_service.confirm_card_check(TEST_UID, CHILD, "order_v", "pay_v")
        assert e.value.status == 402


# ── card check endpoints ─────────────────────────────────────────────────────

def _parent_row():
    return {"uid": TEST_UID, "email": "parent@example.com", "display_name": "Parent",
            "age_group_flag": "adult", "account_status": "active", "birth_year": 1985}


class TestCardCheckEndpoints:
    def test_start_uses_razorpay_when_razorpay_for_everyone(self, client):
        get_db, cur = _mock_db([_parent_row(), None])
        with patch("app.api.v1.endpoints.family.get_db", get_db), \
             patch("app.api.v1.endpoints.family.verify_parent_of"), \
             patch.object(razorpay_service.settings, "PAYMENT_GATEWAY", "razorpay"), \
             patch.object(razorpay_service.settings, "RAZORPAY_KEY_ID", "rzp_test_x"), \
             patch("app.core.geo.detect_country", return_value="IN"), \
             patch.object(razorpay_service, "create_card_check_order",
                          return_value={"id": "order_v", "amount": 100, "currency": "INR"}) as mk, \
             patch("stripe.checkout.Session.create") as stripe_create:
            resp = client.post(f"/api/v1/family/children/{CHILD}/verify/card")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"gateway": "razorpay", "order_id": "order_v", "amount": 100,
                               "currency": "INR", "key_id": "rzp_test_x"}
        assert mk.call_args.args == (TEST_UID, CHILD, "IN")
        stripe_create.assert_not_called()
        assert any("verification_status = 'pending'" in str(c.args[0]) for c in cur.execute.call_args_list)

    def _confirm(self, client, body, confirm=None, sig_ok=True):
        get_db, cur = _mock_db([_parent_row(), {"jurisdiction": "IN"}])
        confirm = confirm or MagicMock(return_value={"payment_id": "pay_v", "amount": 100, "currency": "INR",
                                                     "refund_id": "rfnd_1", "card_country": "IN"})
        with patch("app.api.v1.endpoints.family.get_db", get_db), \
             patch("app.api.v1.endpoints.family.verify_parent_of"), \
             patch("app.api.v1.endpoints.family.invalidate_status_cache"), \
             patch.object(razorpay_service, "verify_razorpay_signature", return_value=sig_ok), \
             patch.object(razorpay_service, "confirm_card_check", confirm):
            resp = client.post(f"/api/v1/family/children/{CHILD}/verify/card/confirm", json=body)
        return resp, cur, confirm

    BODY = {"razorpay_order_id": "order_v", "razorpay_payment_id": "pay_v", "razorpay_signature": "sig"}

    def test_confirm_marks_verified_and_records_refund(self, client):
        resp, cur, confirm = self._confirm(client, self.BODY)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "verified"
        confirm.assert_called_once_with(TEST_UID, CHILD, "order_v", "pay_v")
        sql = [str(c.args[0]) for c in cur.execute.call_args_list]
        assert any("account_status = 'active'" in q for q in sql)
        event = [c for c in cur.execute.call_args_list if "INSERT INTO consent_events" in str(c.args[0])]
        assert event and "rfnd_1" in str(event[0].args[1])

    def test_confirm_rejects_bad_signature(self, client):
        resp, _, confirm = self._confirm(client, self.BODY, sig_ok=False)
        assert resp.status_code == 400
        confirm.assert_not_called()

    @pytest.mark.parametrize("status,code", [(403, "session_mismatch"), (402, "verification_incomplete"),
                                             (503, "gateway_error")])
    def test_confirm_maps_errors(self, client, status, code):
        resp, cur, _ = self._confirm(client, self.BODY,
                                     confirm=MagicMock(side_effect=PurchaseVerificationError(status, "x")))
        assert resp.status_code == status
        assert resp.json()["detail"]["error"] == code
        assert not any("INSERT INTO consent_events" in str(c.args[0]) for c in cur.execute.call_args_list)

    def test_confirm_needs_all_razorpay_fields(self, client):
        resp, _, confirm = self._confirm(client, {"razorpay_payment_id": "pay_v"})
        assert resp.status_code == 400
        confirm.assert_not_called()

    def test_stripe_confirm_still_needs_session_id(self, client):
        resp, _, _ = self._confirm(client, {})
        assert resp.status_code == 400


# ── a card check is never a sale ─────────────────────────────────────────────

class TestCardCheckIsNotASale:
    def test_payment_notes(self):
        p = {"id": "pay_v", "notes": {"uid": TEST_UID, "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE}}
        assert tax_invoice_service._razorpay_uid_and_plan(MagicMock(), p) == (None, None)

    def test_order_notes(self):
        c = MagicMock()
        c.order.fetch.return_value = {"notes": {"uid": TEST_UID, "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE}}
        p = {"id": "pay_v", "order_id": "order_v", "notes": {}}
        assert tax_invoice_service._razorpay_uid_and_plan(c, p) == (None, None)

    def test_plan_purchase_still_found(self):
        c = MagicMock()
        c.order.fetch.return_value = {"notes": {"uid": TEST_UID, "plan_id": "family"}}
        p = {"id": "pay_1", "order_id": "order_1", "notes": {}}
        assert tax_invoice_service._razorpay_uid_and_plan(c, p) == (TEST_UID, "family")

    def test_webhook_capture_of_card_check_grants_no_plan(self, client):
        import hashlib, hmac, json
        event = {"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_v", "status": "captured", "order_id": "order_v", "amount": 100, "currency": "INR",
            "notes": {"uid": TEST_UID, "child_uid": CHILD, "purpose": CARD_CHECK_PURPOSE}}}}}
        raw = json.dumps(event).encode()
        sig = hmac.new(b"whsec", raw, hashlib.sha256).hexdigest()
        with patch("app.api.v1.endpoints.subscriptions.settings.RAZORPAY_WEBHOOK_SECRET", "whsec"), \
             patch.object(razorpay_service.settings, "RAZORPAY_WEBHOOK_SECRET", "whsec"), \
             patch("app.api.v1.endpoints.subscriptions.upsert_subscription_from_stripe") as upsert, \
             patch.object(tax_invoice_service, "issue_invoice") as issue, \
             patch.object(tax_invoice_service, "is_enabled", return_value=True):
            resp = client.post("/api/v1/subscriptions/razorpay/webhook", content=raw,
                               headers={"x-razorpay-signature": sig})
        assert resp.status_code == 200
        upsert.assert_not_called()
        issue.assert_not_called()


# ── admin provisioning ───────────────────────────────────────────────────────

class TestProvisionUsd:
    def _run(self, client, usd_effect):
        from app.main import app
        from app.core.auth import get_admin_user
        app.dependency_overrides[get_admin_user] = lambda: TEST_UID
        plan = {"plan_id": "individual", "name": "Individual", "base_price_cents": 1000,
                "base_price_inr_paise": 69900}
        get_db, cur = _mock_db(plan)

        def provision(plan_id, name, amount, currency="INR"):
            if currency == "USD":
                if isinstance(usd_effect, Exception):
                    raise usd_effect
                return usd_effect
            return "plan_inr_new"
        with patch("app.api.v1.endpoints.admin.get_db", get_db), \
             patch("app.core.config.settings.RAZORPAY_KEY_ID", "rzp_test_x"), \
             patch.object(razorpay_service, "provision_razorpay_plan", side_effect=provision):
            resp = client.post("/api/v1/admin/plans/individual/provision", json={"gateway": "razorpay"})
        return resp, cur

    def test_provisions_inr_and_usd(self, client):
        resp, cur = self._run(client, "plan_usd_new")
        assert resp.status_code == 200, resp.text
        assert resp.json()["provisioned"]["razorpay"] == {"razorpay_plan_id": "plan_inr_new",
                                                          "razorpay_plan_id_usd": "plan_usd_new"}
        assert any("razorpay_plan_id_usd = %s" in str(c.args[0]) for c in cur.execute.call_args_list)

    def test_usd_failure_keeps_inr_plan(self, client):
        resp, cur = self._run(client, ValueError("International payments are not enabled"))
        assert resp.status_code == 200
        body = resp.json()["provisioned"]
        assert body["razorpay"] == {"razorpay_plan_id": "plan_inr_new"}
        assert "International" in body["razorpay_usd_error"]
