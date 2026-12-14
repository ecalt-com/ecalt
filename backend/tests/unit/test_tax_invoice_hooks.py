"""GST hooks, endpoints and PDF (no DB)."""
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.services import tax_invoice_pdf
from app.services import tax_invoice_service as tax

UID = "uid_parent_1"


@pytest.fixture
def gst_on(monkeypatch):
    monkeypatch.setattr(settings, "GST_ENABLED", True)
    monkeypatch.setattr(settings, "GST_GSTIN", "29ZZZZZ0000Z1ZM")
    monkeypatch.setattr(settings, "GST_LEGAL_NAME", "ECALT Private Limited")
    monkeypatch.setattr(settings, "GST_ADDRESS", "Bengaluru")


def _doc(**over):
    base = {
        "id": uuid.uuid4(), "doc_type": "invoice", "number": "INV/26-27/000001", "fy": "2026-27",
        "issued_at": datetime(2026, 12, 14, tzinfo=timezone.utc),
        "supplied_at": datetime(2026, 12, 14, tzinfo=timezone.utc),
        "uid": UID, "buyer_name": "Asha <Rao>", "buyer_email": "a@example.com", "buyer_country": "IN",
        "buyer_state_code": "29", "provider": "razorpay", "provider_payment_id": "pay_1",
        "provider_charge_id": None, "provider_refund_id": None, "original_document_id": None,
        "description": "ECALT Family plan & more", "sac": "999293", "currency": "INR",
        "gross_minor": 19900, "taxable_minor": 16864, "cgst_minor": 1518, "sgst_minor": 1518,
        "igst_minor": 0, "tax_rate_bp": 1800, "supply_type": "intra_state", "place_of_supply": "29",
        "fx_rate_inr": None, "inr_gross_paise": 19900,
        "supplier": {"gstin": "29ZZZZZ0000Z1ZM", "legal_name": "ECALT Private Limited",
                     "trade_name": "ECALT", "address": "Bengaluru", "state_code": "29", "lut_arn": "AD29"},
        "evidence": {},
    }
    base.update(over)
    return base


class TestConfig:
    def test_off_by_default(self, monkeypatch):
        monkeypatch.setattr(settings, "GST_ENABLED", False)
        assert not tax.is_enabled()

    def test_invalid_gstin_keeps_it_off(self, gst_on, monkeypatch):
        monkeypatch.setattr(settings, "GST_GSTIN", "29ZZZZZ0000Z1ZN")
        assert not tax.is_enabled()

    def test_missing_address_keeps_it_off(self, gst_on, monkeypatch):
        monkeypatch.setattr(settings, "GST_ADDRESS", "")
        assert not tax.is_enabled()

    def test_valid_config_is_on(self, gst_on):
        assert tax.is_enabled() and tax.supplier().state_code == "29"


class TestHooksNeverRaise:
    def test_razorpay_payment_swallows_errors(self, gst_on):
        with patch.object(tax, "issue_invoice", side_effect=RuntimeError("db down")):
            tax.on_razorpay_payment(UID, {"id": "pay_1", "status": "captured", "amount": 100, "currency": "INR"})

    def test_razorpay_payment_ignores_uncaptured(self, gst_on):
        with patch.object(tax, "issue_invoice") as issue:
            tax.on_razorpay_payment(UID, {"id": "pay_1", "status": "authorized", "amount": 100})
        issue.assert_not_called()

    def test_razorpay_payment_builds_purchase(self, gst_on):
        payment = {"id": "pay_1", "status": "captured", "amount": 19900, "currency": "INR",
                   "created_at": 1797000000, "card": {"country": "IN"}}
        with patch.object(tax, "issue_invoice") as issue, patch.object(tax, "_plan_description", return_value="d"):
            tax.on_razorpay_payment(UID, payment, "family")
        p = issue.call_args.args[0]
        assert (p.provider, p.provider_payment_id, p.amount_minor, p.evidence.card_country) == \
            ("razorpay", "pay_1", 19900, "IN")

    def test_disabled_does_nothing(self, monkeypatch):
        monkeypatch.setattr(settings, "GST_ENABLED", False)
        with patch.object(tax, "issue_invoice") as issue:
            tax.on_razorpay_payment(UID, {"id": "p", "status": "captured", "amount": 1})
            tax.on_stripe_invoice_paid({"id": "in_1", "amount_paid": 100})
        issue.assert_not_called()

    def test_stripe_invoice_swallows_errors(self, gst_on):
        with patch.object(tax, "_uid_for_stripe", side_effect=RuntimeError("x")):
            tax.on_stripe_invoice_paid({"id": "in_1", "amount_paid": 100})

    def test_razorpay_event_finds_uid_through_order(self, gst_on):
        client = MagicMock()
        client.order.fetch.return_value = {"notes": {"uid": UID, "plan_id": "family"}}
        payment = {"id": "pay_1", "status": "captured", "order_id": "order_1", "notes": []}
        with patch("app.services.razorpay_service.get_razorpay_client", return_value=client), \
             patch.object(tax, "on_razorpay_payment") as hook:
            tax.on_razorpay_payment_event(payment)
        hook.assert_called_once_with(UID, payment, "family")

    def test_razorpay_event_finds_uid_through_subscription(self, gst_on):
        client = MagicMock()
        client.invoice.fetch.return_value = {"subscription_id": "sub_1"}
        client.subscription.fetch.return_value = {"notes": {"uid": UID, "plan_id": "student"}}
        payment = {"id": "pay_1", "status": "captured", "invoice_id": "inv_1"}
        with patch("app.services.razorpay_service.get_razorpay_client", return_value=client), \
             patch.object(tax, "on_razorpay_payment") as hook:
            tax.on_razorpay_payment_event(payment)
        hook.assert_called_once_with(UID, payment, "student")


class TestStripeChargeLookup:
    def test_old_api_invoice_charge(self):
        stripe = MagicMock()
        stripe.Charge.retrieve.return_value = {"id": "ch_1"}
        assert tax._stripe_charge_for_invoice(stripe, {"id": "in_1", "charge": "ch_1"}) == {"id": "ch_1"}
        stripe.Charge.retrieve.assert_called_once_with("ch_1", expand=["balance_transaction"])

    def test_new_api_invoice_payments(self):
        stripe = MagicMock()
        stripe.InvoicePayment.list.return_value.data = [{"payment": {"type": "payment_intent", "payment_intent": "pi_1"}}]
        stripe.PaymentIntent.retrieve.return_value = {"latest_charge": "ch_2"}
        stripe.Charge.retrieve.return_value = {"id": "ch_2"}
        assert tax._stripe_charge_for_invoice(stripe, {"id": "in_1"}) == {"id": "ch_2"}

    def test_export_evidence_from_charge(self, gst_on):
        charge = {"id": "ch_1", "billing_details": {"address": {"country": "US"}},
                  "payment_method_details": {"card": {"country": "US"}},
                  "balance_transaction": {"currency": "inr", "exchange_rate": 84.5, "amount": 84416}}
        invoice = {"id": "in_1", "amount_paid": 999, "currency": "usd", "created": 1797000000,
                   "lines": {"data": [{"price": {"id": "price_x"}}]}}
        with patch.object(tax, "_uid_for_stripe", return_value=UID), \
             patch.object(tax, "_stripe_charge_for_invoice", return_value=charge), \
             patch.object(tax, "_plan_description", return_value="d"), \
             patch.object(tax, "get_db"), \
             patch.object(tax, "issue_invoice") as issue:
            tax.on_stripe_invoice_paid(invoice, plan_id="family")
        p = issue.call_args.args[0]
        assert (p.currency, p.evidence.billing_country, p.fx_rate_inr, p.inr_gross_paise, p.provider_charge_id) == \
            ("USD", "US", 84.5, 84416, "ch_1")


class TestPdf:
    @pytest.mark.parametrize("over", [
        {},
        {"supply_type": "inter_state", "place_of_supply": "27", "cgst_minor": 0, "sgst_minor": 0, "igst_minor": 3036},
        {"supply_type": "export_lut", "place_of_supply": "US", "currency": "USD", "gross_minor": 999,
         "taxable_minor": 999, "cgst_minor": 0, "sgst_minor": 0, "tax_rate_bp": 0, "fx_rate_inr": 84.5,
         "inr_gross_paise": 84416},
        {"doc_type": "credit_note", "number": "CN/26-27/000001", "original_number": "INV/26-27/000001",
         "original_issued_at": datetime(2026, 12, 1, tzinfo=timezone.utc), "provider_refund_id": "rfnd_1"},
    ])
    def test_renders(self, over):
        pdf = tax_invoice_pdf.render(_doc(**over))
        assert pdf.startswith(b"%PDF") and len(pdf) > 1000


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


class TestEndpoints:
    def test_list_when_disabled(self, parent_client, monkeypatch):
        monkeypatch.setattr(settings, "GST_ENABLED", False)
        r = parent_client.get("/api/v1/invoices")
        assert r.status_code == 200 and r.json() == {"enabled": False, "documents": []}

    def test_list(self, parent_client, gst_on):
        with patch.object(tax, "list_for_user", return_value=[_doc()]):
            r = parent_client.get("/api/v1/invoices")
        assert r.status_code == 200
        assert r.json()["documents"][0]["number"] == "INV/26-27/000001"
        assert "supplier" not in r.json()["documents"][0]

    def test_pdf_of_own_invoice(self, parent_client, gst_on):
        with patch.object(tax, "get_document", return_value=_doc()):
            r = parent_client.get(f"/api/v1/invoices/{uuid.uuid4()}/pdf")
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
        assert 'filename="INV-26-27-000001.pdf"' in r.headers["content-disposition"]

    def test_pdf_of_someone_elses_invoice_is_404(self, parent_client, gst_on):
        with patch.object(tax, "get_document", return_value=_doc(uid="someone_else")):
            r = parent_client.get(f"/api/v1/invoices/{uuid.uuid4()}/pdf")
        assert r.status_code == 404

    def test_admin_routes_need_admin(self):
        from app.main import app
        with TestClient(app, raise_server_exceptions=False) as c:
            assert c.get("/api/v1/admin/tax/documents?month=2026-12").status_code in (401, 403)
            assert c.post("/api/v1/admin/tax/backfill").status_code in (401, 403)


class TestWebhooksCallHooks:
    @pytest.fixture
    def anon(self):
        from app.main import app
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c

    def test_razorpay_payment_captured_and_refund(self, anon, monkeypatch):
        monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "whsec")

        def post(event):
            body = json.dumps(event).encode()
            sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
            return anon.post("/api/v1/subscriptions/razorpay/webhook", content=body,
                             headers={"x-razorpay-signature": sig})

        payment = {"id": "pay_1", "status": "captured", "notes": {}}
        refund = {"id": "rfnd_1", "payment_id": "pay_1", "amount": 100, "status": "processed"}
        with patch.object(tax, "on_razorpay_payment_event") as pay_hook, \
             patch.object(tax, "on_razorpay_refund") as refund_hook:
            assert post({"event": "payment.captured", "payload": {"payment": {"entity": payment}}}).status_code == 200
            assert post({"event": "refund.processed", "payload": {"refund": {"entity": refund}}}).status_code == 200
        pay_hook.assert_called_once_with(payment)
        refund_hook.assert_called_once_with(refund)

    def test_stripe_invoice_paid(self, anon, monkeypatch):
        monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_x")
        event = {"type": "invoice.paid", "data": {"object": {"id": "in_1"}}}
        with patch("stripe.Webhook.construct_event", return_value=event), \
             patch.object(tax, "on_stripe_invoice_paid") as hook:
            r = anon.post("/api/v1/subscriptions/webhook", content=b"{}", headers={"stripe-signature": "x"})
        assert r.status_code == 200
        hook.assert_called_once_with({"id": "in_1"})


class TestBackfillReportsErrors:
    def test_provider_failure_is_reported_not_hidden(self, gst_on, monkeypatch):
        monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_x")
        monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "s")
        monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
        client = MagicMock()
        client.payment.all.side_effect = RuntimeError("Too many requests")
        with patch("app.services.razorpay_service.get_razorpay_client", return_value=client):
            counts = tax.backfill(3)
        assert counts["razorpay_payments"] == 0
        assert counts["errors"] and "Too many requests" in counts["errors"][0]


class TestPaymentConfigFlag:
    def test_config_reports_gst(self, monkeypatch):
        from app.main import app
        monkeypatch.setattr(settings, "GST_ENABLED", False)
        with TestClient(app) as c:
            assert c.get("/api/v1/subscriptions/config").json()["gst_enabled"] is False
        monkeypatch.setattr(settings, "GST_ENABLED", True)
        monkeypatch.setattr(settings, "GST_GSTIN", "29ZZZZZ0000Z1ZM")
        monkeypatch.setattr(settings, "GST_LEGAL_NAME", "X")
        monkeypatch.setattr(settings, "GST_ADDRESS", "Y")
        with TestClient(app) as c:
            assert c.get("/api/v1/subscriptions/config").json()["gst_enabled"] is True
