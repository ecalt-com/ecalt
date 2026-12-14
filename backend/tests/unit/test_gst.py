"""GST rules (app/services/gst.py): pure functions, no DB."""
from datetime import datetime, timezone

import pytest

from app.services import gst

KA = "29ZZZZZ0000Z1ZM"     # synthetic Karnataka GSTIN (valid checksum, no real holder)
MH = "27ZZZZZ0000Z1ZQ"     # synthetic Maharashtra GSTIN


def supplier(gstin=KA, lut="AD290000000000X"):
    return gst.Supplier(gstin=gstin, legal_name="ECALT Pvt Ltd", trade_name="ECALT",
                        address="Bengaluru", lut_arn=lut, sac="999293", rate_bp=1800)


class TestGstin:
    @pytest.mark.parametrize("g", [KA, MH, MH.lower()])
    def test_valid(self, g):
        assert gst.gstin_is_valid(g)

    @pytest.mark.parametrize("g", ["", "27ZZZZZ0000Z1ZR", "99ZZZZZ0000Z1ZQ", "27ZZZZZ0000Z1Z", "27ZZZZZ0000Z0ZQ"])
    def test_invalid(self, g):
        assert not gst.gstin_is_valid(g)

    def test_state_code(self):
        assert supplier().state_code == "29"


class TestClassify:
    def test_inr_without_state_is_intra_state_in_supplier_state(self):
        assert gst.classify(supplier(), "INR", gst.Evidence()) == ("intra_state", "29", "IN")

    def test_inr_buyer_in_other_state_is_inter_state(self):
        assert gst.classify(supplier(), "INR", gst.Evidence(state_code="27")) == ("inter_state", "27", "IN")

    def test_unknown_state_code_falls_back_to_supplier_state(self):
        assert gst.classify(supplier(), "INR", gst.Evidence(state_code="99"))[0] == "intra_state"

    def test_inr_with_foreign_card_is_still_domestic(self):
        # Export needs payment in convertible foreign exchange.
        assert gst.classify(supplier(), "INR", gst.Evidence(card_country="US"))[0] == "intra_state"

    def test_usd_buyer_abroad_with_lut_is_zero_rated_export(self):
        assert gst.classify(supplier(), "USD", gst.Evidence(billing_country="US", card_country="US")) == \
            ("export_lut", "US", "US")

    def test_usd_without_lut_is_export_with_igst(self):
        assert gst.classify(supplier(lut=""), "USD", gst.Evidence(billing_country="GB"))[0] == "export_igst"

    def test_usd_with_any_indian_evidence_is_domestic(self):
        assert gst.classify(supplier(), "USD", gst.Evidence(billing_country="US", card_country="IN"))[0] == "intra_state"

    def test_usd_with_no_evidence_is_domestic(self):
        assert gst.classify(supplier(), "USD", gst.Evidence())[0] == "intra_state"


class TestCompute:
    def test_inclusive_split_199_rupees(self):
        b = gst.compute(supplier(), 19900, "INR", gst.Evidence())
        assert (b.taxable, b.cgst, b.sgst, b.igst) == (16864, 1518, 1518, 0)
        assert b.taxable + b.cgst + b.sgst + b.igst == 19900

    def test_odd_tax_puts_extra_paisa_in_sgst(self):
        b = gst.compute(supplier(), 100, "INR", gst.Evidence())
        assert b.taxable + b.cgst + b.sgst == 100
        assert b.sgst - b.cgst in (0, 1)

    def test_inter_state_is_all_igst(self):
        b = gst.compute(supplier(), 49900, "INR", gst.Evidence(state_code="27"))
        assert b.cgst == b.sgst == 0 and b.igst == 49900 - b.taxable

    def test_export_lut_has_no_tax(self):
        b = gst.compute(supplier(), 999, "USD", gst.Evidence(billing_country="US"))
        assert (b.taxable, b.igst, b.rate_bp) == (999, 0, 0)

    def test_export_igst(self):
        b = gst.compute(supplier(lut=""), 999, "USD", gst.Evidence(billing_country="US"))
        assert b.igst == 999 - b.taxable and b.igst > 0

    @pytest.mark.parametrize("gross", [1, 2, 99, 118, 19900, 123457, 10**9 + 7])
    def test_parts_always_sum_to_gross(self, gross):
        for ev in (gst.Evidence(), gst.Evidence(state_code="27")):
            b = gst.compute(supplier(), gross, "INR", ev)
            assert b.taxable + b.cgst + b.sgst + b.igst == gross

    def test_credit_note_uses_original_terms(self):
        original = {"tax_rate_bp": 1800, "supply_type": "inter_state", "place_of_supply": "27",
                    "buyer_country": "IN"}
        b = gst.compute_like(original, 10000)
        assert b.supply_type == "inter_state" and b.igst + b.taxable == 10000


class TestNumbering:
    @pytest.mark.parametrize("when,fy", [
        (datetime(2026, 4, 1, 0, 30, tzinfo=gst.IST), "2026-27"),
        (datetime(2027, 3, 31, 23, 59, tzinfo=gst.IST), "2026-27"),
        # 31 Mar 19:00 UTC is already 1 Apr in India.
        (datetime(2027, 3, 31, 19, 0, tzinfo=timezone.utc), "2027-28"),
        (datetime(2027, 1, 15, tzinfo=timezone.utc), "2026-27"),
    ])
    def test_financial_year_in_ist(self, when, fy):
        assert gst.financial_year(when) == fy

    def test_document_number_format(self):
        n = gst.document_number("INV", "2026-27", 123)
        assert n == "INV/26-27/000123" and len(n) <= 16

    def test_document_number_rejects_long_prefix(self):
        with pytest.raises(ValueError):
            gst.document_number("ECALTINV", "2026-27", 1)


class TestFormatting:
    def test_indian_grouping(self):
        assert gst.format_money(12345678, "INR") == "INR 1,23,456.78"
        assert gst.format_money(19900, "INR") == "INR 199.00"

    def test_usd(self):
        assert gst.format_money(123456, "USD") == "USD 1,234.56"

    def test_utgst_label(self):
        assert gst.sgst_label("04") == "UTGST" and gst.sgst_label("29") == "SGST"

    def test_place_label(self):
        assert gst.place_label("intra_state", "29") == "Karnataka (29)"
        assert gst.place_label("export_lut", "US") == "Outside India (US)"
