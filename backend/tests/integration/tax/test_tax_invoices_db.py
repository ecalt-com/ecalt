"""GST invoices against real Postgres (migration 033): gapless numbering,
idempotency, credit-note caps, retention trigger, reports."""
from datetime import datetime, timezone
from unittest.mock import patch

import psycopg2
import pytest

from app.core.config import settings
from app.services import gst
from app.services import tax_invoice_service as tax

pytestmark = pytest.mark.schools_db

UID = "uid_tax_parent"


@pytest.fixture(autouse=True)
def gst_on(monkeypatch, db):
    monkeypatch.setattr(settings, "GST_ENABLED", True)
    monkeypatch.setattr(settings, "GST_GSTIN", "29AAGCB7383J1Z4")
    monkeypatch.setattr(settings, "GST_LEGAL_NAME", "ECALT Private Limited")
    monkeypatch.setattr(settings, "GST_ADDRESS", "1 MG Road, Bengaluru 560001")
    monkeypatch.setattr(settings, "GST_LUT_ARN", "AD2903260000001")
    monkeypatch.setattr(settings, "GST_EFFECTIVE_FROM", "")
    with db.cursor() as cur:
        cur.execute("INSERT INTO users (uid, email, display_name) VALUES (%s, %s, %s)",
                    (UID, "parent@example.com", "Asha Rao"))


def purchase(pid="pay_1", amount=19900, currency="INR", when=None, **kw):
    return tax.Purchase(
        uid=UID, provider=kw.pop("provider", "razorpay"), provider_payment_id=pid,
        currency=currency, amount_minor=amount,
        paid_at=when or datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc),
        description="ECALT Family plan", **kw,
    )


def test_issues_numbered_invoice_with_buyer_and_tax(db):
    doc = tax.issue_invoice(purchase())
    assert doc["number"] == "INV/26-27/000001"
    assert doc["buyer_name"] == "Asha Rao" and doc["buyer_email"] == "parent@example.com"
    assert (doc["supply_type"], doc["place_of_supply"]) == ("intra_state", "29")
    assert (doc["taxable_minor"], doc["cgst_minor"], doc["sgst_minor"]) == (16864, 1518, 1518)
    assert doc["inr_gross_paise"] == 19900
    assert doc["supplier"]["gstin"] == "29AAGCB7383J1Z4"


def test_same_payment_twice_gives_same_invoice(db):
    a = tax.issue_invoice(purchase())
    b = tax.issue_invoice(purchase())
    assert a["id"] == b["id"]
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM tax_documents")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT next_no FROM tax_document_series WHERE series='invoice'")
        assert cur.fetchone()[0] == 2  # no number burnt


def test_numbers_are_consecutive_and_restart_each_financial_year(db):
    n1 = tax.issue_invoice(purchase("pay_1"))["number"]
    n2 = tax.issue_invoice(purchase("pay_2"))["number"]
    n3 = tax.issue_invoice(purchase("pay_3", when=datetime(2027, 4, 1, 1, 0, tzinfo=gst.IST)))["number"]
    assert (n1, n2, n3) == ("INV/26-27/000001", "INV/26-27/000002", "INV/27-28/000001")


def test_concurrent_duplicate_gives_number_back(db):
    """If the insert hits the unique payment index, the number is rolled back."""
    tax.issue_invoice(purchase("pay_1"))
    with patch.object(tax, "_existing", side_effect=[None, {"number": "INV/26-27/000001"}]):
        doc = tax.issue_invoice(purchase("pay_1"))
    assert doc["number"] == "INV/26-27/000001"
    assert tax.issue_invoice(purchase("pay_2"))["number"] == "INV/26-27/000002"


def test_export_under_lut(db):
    doc = tax.issue_invoice(purchase("in_1", 999, "USD", provider="stripe",
                                     evidence=gst.Evidence(billing_country="US", card_country="US"),
                                     fx_rate_inr=84.5, inr_gross_paise=84416))
    assert (doc["supply_type"], doc["igst_minor"], doc["taxable_minor"]) == ("export_lut", 0, 999)
    assert doc["buyer_state_code"] is None and doc["buyer_country"] == "US"


def test_disabled_or_before_effective_date_issues_nothing(db, monkeypatch):
    monkeypatch.setattr(settings, "GST_EFFECTIVE_FROM", "2027-01-01")
    assert tax.issue_invoice(purchase()) is None
    monkeypatch.setattr(settings, "GST_EFFECTIVE_FROM", "")
    monkeypatch.setattr(settings, "GST_GSTIN", "29AAGCB7383J1Z5")  # bad checksum
    assert tax.issue_invoice(purchase()) is None


def test_partial_and_full_refunds_are_capped(db):
    inv = tax.issue_invoice(purchase())
    when = datetime(2026, 12, 20, tzinfo=timezone.utc)
    cn1 = tax.issue_credit_note("razorpay", "rfnd_1", 5000, when, provider_payment_id="pay_1")
    assert cn1["number"] == "CN/26-27/000001"
    assert cn1["original_document_id"] == inv["id"]
    assert cn1["taxable_minor"] + cn1["cgst_minor"] + cn1["sgst_minor"] == 5000
    # Asking for more than is left credits only the remainder.
    cn2 = tax.issue_credit_note("razorpay", "rfnd_2", 99999, when, provider_payment_id="pay_1")
    assert cn2["gross_minor"] == 19900 - 5000
    assert tax.issue_credit_note("razorpay", "rfnd_3", 100, when, provider_payment_id="pay_1") is None
    # Same refund again: same credit note.
    assert tax.issue_credit_note("razorpay", "rfnd_1", 5000, when, provider_payment_id="pay_1")["id"] == cn1["id"]


def test_refund_without_invoice_is_skipped(db):
    assert tax.issue_credit_note("razorpay", "rfnd_x", 100, datetime.now(timezone.utc),
                                 provider_payment_id="pay_unknown") is None


def test_stripe_refund_found_by_charge(db):
    tax.issue_invoice(purchase("in_9", 999, "USD", provider="stripe", provider_charge_id="ch_9",
                               evidence=gst.Evidence(billing_country="US")))
    cn = tax.issue_credit_note("stripe", "re_9", 999, datetime.now(timezone.utc), provider_charge_id="ch_9")
    assert cn and cn["supply_type"] == "export_lut"


def test_documents_cannot_be_deleted(db):
    tax.issue_invoice(purchase())
    with pytest.raises(psycopg2.Error):
        with db.cursor() as cur:
            cur.execute("DELETE FROM tax_documents")


def test_reports(db):
    tax.issue_invoice(purchase("pay_1"))
    tax.issue_invoice(purchase("pay_2", 49900))
    tax.issue_invoice(purchase("in_1", 999, "USD", provider="stripe",
                               evidence=gst.Evidence(billing_country="US"), inr_gross_paise=84416))
    tax.issue_credit_note("razorpay", "rfnd_1", 19900, datetime(2026, 12, 20, tzinfo=timezone.utc),
                          provider_payment_id="pay_1")
    docs = tax.documents_between(datetime(2026, 12, 1).date(), datetime(2027, 1, 1).date())
    assert len(docs) == 4

    b2cs = tax.report_csv("b2cs", docs).splitlines()
    # pay_1 is fully credited, so only pay_2 (499.00) remains in Karnataka.
    assert b2cs[1].startswith("29,Karnataka,intra_state,18.0,422.88,")

    exports = tax.report_csv("exports", docs).splitlines()
    assert len(exports) == 2 and ",WOPAY,US,USD,9.99,844.16," in exports[1]

    register = tax.report_csv("register", docs).splitlines()
    assert len(register) == 5 and any("INV/26-27/000001" in r and r.startswith("credit_note") for r in register)


def test_user_listing_is_scoped(db):
    tax.issue_invoice(purchase())
    assert [d["number"] for d in tax.list_for_user(UID)] == ["INV/26-27/000001"]
    assert tax.list_for_user("someone_else") == []
