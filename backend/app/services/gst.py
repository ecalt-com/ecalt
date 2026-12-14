"""GST rules for ECALT as a GST-registered Indian supplier of online education.

Pure functions, no database or network. See plans/global-payments/tax.md for
the rules and the points a chartered accountant must confirm (VERIFY).

- Prices are tax-inclusive: the amount the customer paid is the invoice total
  and the tax is taken out of it.
- Domestic (INR): place of supply is the buyer's state when we have it on
  record, otherwise the supplier's state (IGST Act s.12(2)(b)). Same state:
  CGST + SGST (UTGST in a union territory without a legislature). Different
  state: IGST.
- Export (foreign currency, buyer located outside India): zero-rated under an
  LUT, or IGST charged (and later refunded) without one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

IST = timezone(timedelta(hours=5, minutes=30))

STATE_NAMES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab",
    "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana", "07": "Delhi",
    "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram",
    "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra", "29": "Karnataka", "30": "Goa", "31": "Lakshadweep",
    "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory",
}

# Union territories without a legislature charge UTGST instead of SGST.
UT_WITHOUT_LEGISLATURE = {"04", "26", "31", "35", "38"}

_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_DOC_NUMBER_RE = re.compile(r"^[A-Za-z0-9/-]{1,16}$")


def gstin_is_valid(gstin: str) -> bool:
    """Format, known state code and the mod-36 check character."""
    gstin = (gstin or "").strip().upper()
    if not _GSTIN_RE.match(gstin) or gstin[:2] not in STATE_NAMES:
        return False
    total = 0
    for i, ch in enumerate(gstin[:14]):
        product = _GSTIN_CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    check = _GSTIN_CHARS[(36 - total % 36) % 36]
    return gstin[14] == check


@dataclass(frozen=True)
class Supplier:
    gstin: str
    legal_name: str
    trade_name: str
    address: str
    lut_arn: str
    sac: str
    rate_bp: int

    @property
    def state_code(self) -> str:
        return self.gstin[:2]

    def as_json(self) -> dict:
        return {
            "gstin": self.gstin, "legal_name": self.legal_name, "trade_name": self.trade_name,
            "address": self.address, "state_code": self.state_code, "lut_arn": self.lut_arn,
        }


@dataclass(frozen=True)
class Evidence:
    """Where the buyer is. Countries are ISO alpha-2."""
    billing_country: Optional[str] = None
    card_country: Optional[str] = None
    state_code: Optional[str] = None      # Indian buyer's GST state code, if on record

    def as_json(self) -> dict:
        return {k: v for k, v in {
            "billing_country": self.billing_country,
            "card_country": self.card_country,
            "state_code": self.state_code,
        }.items() if v}


@dataclass(frozen=True)
class Breakdown:
    supply_type: str          # intra_state | inter_state | export_lut | export_igst
    place_of_supply: str      # state code, or country code for exports
    buyer_country: Optional[str]
    rate_bp: int
    gross: int
    taxable: int
    cgst: int
    sgst: int
    igst: int


def classify(supplier: Supplier, currency: str, ev: Evidence) -> tuple[str, str, Optional[str]]:
    """(supply_type, place_of_supply, buyer_country).

    Export only when paid in foreign currency AND every piece of location
    evidence we have is outside India. No evidence, or any Indian evidence,
    is treated as domestic (the conservative choice: GST is charged).
    """
    countries = {c.upper() for c in (ev.billing_country, ev.card_country) if c}
    if currency.upper() != "INR" and countries and "IN" not in countries:
        country = (ev.billing_country or ev.card_country).upper()
        return ("export_lut" if supplier.lut_arn else "export_igst"), country, country

    pos = ev.state_code if ev.state_code in STATE_NAMES else supplier.state_code
    supply = "intra_state" if pos == supplier.state_code else "inter_state"
    return supply, pos, "IN"


def split_inclusive(gross: int, rate_bp: int) -> tuple[int, int]:
    """(taxable, tax) from a tax-inclusive amount in minor units, half-up rounding."""
    taxable = int((Decimal(gross) * 10000 / Decimal(10000 + rate_bp)).quantize(Decimal(1), ROUND_HALF_UP))
    return taxable, gross - taxable


def compute(supplier: Supplier, gross: int, currency: str, ev: Evidence) -> Breakdown:
    supply, pos, country = classify(supplier, currency, ev)
    if supply == "export_lut":
        return Breakdown(supply, pos, country, 0, gross, gross, 0, 0, 0)
    taxable, tax = split_inclusive(gross, supplier.rate_bp)
    if supply == "intra_state":
        cgst = tax // 2
        return Breakdown(supply, pos, country, supplier.rate_bp, gross, taxable, cgst, tax - cgst, 0)
    return Breakdown(supply, pos, country, supplier.rate_bp, gross, taxable, 0, 0, tax)


def compute_like(original: dict, gross: int) -> Breakdown:
    """Breakdown for a credit note: same supply type, rate and place as the
    invoice it reverses, on the refunded amount."""
    rate = original["tax_rate_bp"]
    supply = original["supply_type"]
    pos = original["place_of_supply"]
    country = original.get("buyer_country")
    if supply == "export_lut" or rate == 0:
        return Breakdown(supply, pos, country, rate, gross, gross, 0, 0, 0)
    taxable, tax = split_inclusive(gross, rate)
    if supply == "intra_state":
        cgst = tax // 2
        return Breakdown(supply, pos, country, rate, gross, taxable, cgst, tax - cgst, 0)
    return Breakdown(supply, pos, country, rate, gross, taxable, 0, 0, tax)


def financial_year(when: datetime) -> str:
    """'2026-27' for any IST date from 1 Apr 2026 to 31 Mar 2027."""
    d = when.astimezone(IST).date() if when.tzinfo else when.date()
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def document_number(prefix: str, fy: str, seq: int) -> str:
    """'INV/26-27/000123'. GST allows at most 16 characters: letters, digits, '-' and '/'."""
    short_fy = f"{fy[2:4]}-{fy[-2:]}"
    number = f"{prefix}/{short_fy}/{seq:06d}"
    if not _DOC_NUMBER_RE.match(number):
        raise ValueError(f"document number {number!r} breaks the GST format (max 16 chars)")
    return number


def sgst_label(state_code: str) -> str:
    return "UTGST" if state_code in UT_WITHOUT_LEGISLATURE else "SGST"


def place_label(supply_type: str, place: str) -> str:
    if supply_type.startswith("export"):
        return f"Outside India ({place})"
    return f"{STATE_NAMES.get(place, place)} ({place})"


def format_money(minor: int, currency: str) -> str:
    """'INR 1,23,456.78' (Indian grouping) or 'USD 1,234.56'."""
    currency = currency.upper()
    exponent = 0 if currency in {"JPY", "KRW", "VND"} else 2
    neg = minor < 0
    minor = abs(minor)
    whole, frac = divmod(minor, 10 ** exponent) if exponent else (minor, 0)
    digits = str(whole)
    if currency == "INR" and len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    else:
        digits = f"{whole:,}"
    out = f"{currency} {digits}" + (f".{frac:0{exponent}d}" if exponent else "")
    return f"-{out}" if neg else out


def effective_from(value: str) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None
