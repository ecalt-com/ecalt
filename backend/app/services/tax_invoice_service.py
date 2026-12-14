"""GST tax invoices and credit notes (plans/global-payments/tax.md).

- issue_invoice / issue_credit_note: idempotent per provider payment / refund,
  gapless numbering per financial year.
- on_razorpay_payment / on_razorpay_refund / on_stripe_invoice_paid /
  on_stripe_charge_refunded: called from the payment routes and webhooks.
  They never raise: a tax failure must not break a payment. The daily
  backfill (and the admin endpoint) issues anything that was missed.
"""
from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

from fastapi import HTTPException
from psycopg2.extras import Json

from app.core.config import settings
from app.core.database import get_db
from app.services import gst

logger = logging.getLogger(__name__)

_DOC_COLUMNS = (
    "id, doc_type, number, fy, issued_at, supplied_at, uid, buyer_name, buyer_email, "
    "buyer_country, buyer_state_code, provider, provider_payment_id, provider_charge_id, "
    "provider_refund_id, original_document_id, description, sac, currency, gross_minor, "
    "taxable_minor, cgst_minor, sgst_minor, igst_minor, tax_rate_bp, supply_type, "
    "place_of_supply, fx_rate_inr, inr_gross_paise, supplier, evidence"
)


# ── configuration ─────────────────────────────────────────────────────────────

def supplier() -> Optional[gst.Supplier]:
    """The configured supplier, or None when GST invoicing is off or misconfigured."""
    if not settings.GST_ENABLED:
        return None
    gstin = settings.GST_GSTIN.strip().upper()
    if not gst.gstin_is_valid(gstin) or not settings.GST_LEGAL_NAME or not settings.GST_ADDRESS:
        logger.error("gst.misconfigured: GST_ENABLED is on but GSTIN/legal name/address is missing or invalid")
        return None
    return gst.Supplier(
        gstin=gstin,
        legal_name=settings.GST_LEGAL_NAME.strip(),
        trade_name=settings.GST_TRADE_NAME.strip(),
        address=settings.GST_ADDRESS.strip(),
        lut_arn=settings.GST_LUT_ARN.strip(),
        sac=settings.GST_SAC_CODE.strip(),
        rate_bp=settings.GST_RATE_BP,
    )


def is_enabled() -> bool:
    return supplier() is not None


def _before_effective_date(when: datetime) -> bool:
    start = gst.effective_from(settings.GST_EFFECTIVE_FROM)
    return bool(start and when.astimezone(gst.IST).date() < start)


# ── issuing ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Purchase:
    uid: str
    provider: str                     # razorpay | stripe
    provider_payment_id: str          # pay_… / in_…
    currency: str
    amount_minor: int
    paid_at: datetime
    description: str
    evidence: gst.Evidence = gst.Evidence()
    provider_charge_id: Optional[str] = None
    fx_rate_inr: Optional[float] = None
    inr_gross_paise: Optional[int] = None


class _Duplicate(HTTPException):
    """A concurrent call issued the same document first. Raised inside get_db()
    to roll back (giving the number back); get_db() re-raises HTTPException
    unchanged, so the caller can catch it and return the existing document."""

    def __init__(self):
        super().__init__(status_code=409, detail="duplicate tax document")


def _next_number(cur, series: str, prefix: str, fy: str) -> str:
    cur.execute(
        "INSERT INTO tax_document_series (series, fy) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (series, fy),
    )
    cur.execute(
        "UPDATE tax_document_series SET next_no = next_no + 1 "
        "WHERE series = %s AND fy = %s RETURNING next_no - 1 AS n",
        (series, fy),
    )
    return gst.document_number(prefix, fy, cur.fetchone()["n"])


def _existing(provider: str, key_col: str, key: str, doc_type: str) -> Optional[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM tax_documents "
                f"WHERE provider = %s AND {key_col} = %s AND doc_type = %s",
                (provider, key, doc_type),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def issue_invoice(p: Purchase) -> Optional[dict]:
    """Issue the tax invoice for a captured payment. Returns the document, the
    existing one if it was already issued, or None when GST is off or the
    payment predates GST_EFFECTIVE_FROM."""
    sup = supplier()
    if sup is None or _before_effective_date(p.paid_at):
        return None
    found = _existing(p.provider, "provider_payment_id", p.provider_payment_id, "invoice")
    if found:
        return found

    b = gst.compute(sup, p.amount_minor, p.currency, p.evidence)
    fy = gst.financial_year(p.paid_at)
    inr_gross = p.inr_gross_paise
    if inr_gross is None and p.currency.upper() == "INR":
        inr_gross = p.amount_minor

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT display_name, email FROM users WHERE uid = %s", (p.uid,))
                buyer = cur.fetchone() or {}
                number = _next_number(cur, "invoice", settings.GST_INVOICE_PREFIX, fy)
                cur.execute(
                    f"""
                    INSERT INTO tax_documents
                      (doc_type, number, fy, supplied_at, uid, buyer_name, buyer_email,
                       buyer_country, buyer_state_code, provider, provider_payment_id,
                       provider_charge_id, description, sac, currency, gross_minor,
                       taxable_minor, cgst_minor, sgst_minor, igst_minor, tax_rate_bp,
                       supply_type, place_of_supply, fx_rate_inr, inr_gross_paise,
                       supplier, evidence)
                    VALUES ('invoice', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING {_DOC_COLUMNS}
                    """,
                    (number, fy, p.paid_at, p.uid, buyer.get("display_name"), buyer.get("email"),
                     b.buyer_country, None if b.supply_type.startswith("export") else b.place_of_supply,
                     p.provider, p.provider_payment_id, p.provider_charge_id, p.description,
                     sup.sac, p.currency.upper(), b.gross, b.taxable, b.cgst, b.sgst, b.igst,
                     b.rate_bp, b.supply_type, b.place_of_supply, p.fx_rate_inr, inr_gross,
                     Json(sup.as_json()), Json(p.evidence.as_json())),
                )
                row = cur.fetchone()
                if row is None:
                    raise _Duplicate()  # a concurrent call won; roll back to give the number back
                doc = dict(row)
    except _Duplicate:
        return _existing(p.provider, "provider_payment_id", p.provider_payment_id, "invoice")

    logger.info("gst.invoice.issued", extra={"number": doc["number"], "uid": p.uid,
                                             "supply_type": b.supply_type})
    return doc


def issue_credit_note(
    provider: str,
    provider_refund_id: str,
    refund_minor: int,
    refunded_at: datetime,
    *,
    provider_payment_id: Optional[str] = None,
    provider_charge_id: Optional[str] = None,
) -> Optional[dict]:
    """Credit note for a refund, against the invoice of the refunded payment.
    None when GST is off or the payment has no invoice (e.g. it predates GST)."""
    sup = supplier()
    if sup is None:
        return None
    found = _existing(provider, "provider_refund_id", provider_refund_id, "credit_note")
    if found:
        return found

    with get_db() as conn:
        with conn.cursor() as cur:
            if provider_payment_id:
                cur.execute(
                    f"SELECT {_DOC_COLUMNS} FROM tax_documents WHERE provider = %s "
                    "AND provider_payment_id = %s AND doc_type = 'invoice'",
                    (provider, provider_payment_id),
                )
            else:
                cur.execute(
                    f"SELECT {_DOC_COLUMNS} FROM tax_documents WHERE provider = %s "
                    "AND provider_charge_id = %s AND doc_type = 'invoice'",
                    (provider, provider_charge_id),
                )
            original = cur.fetchone()
    if not original:
        logger.warning("gst.credit_note.no_invoice", extra={"provider": provider,
                                                           "refund_id": provider_refund_id})
        return None
    original = dict(original)

    fy = gst.financial_year(refunded_at)
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                # Lock the invoice so two refunds can't both pass the cap.
                cur.execute("SELECT id FROM tax_documents WHERE id = %s FOR UPDATE", (original["id"],))
                cur.execute(
                    "SELECT COALESCE(SUM(gross_minor), 0) AS credited FROM tax_documents "
                    "WHERE original_document_id = %s",
                    (original["id"],),
                )
                remaining = original["gross_minor"] - cur.fetchone()["credited"]
                amount = min(refund_minor, remaining)
                if amount <= 0:
                    logger.warning("gst.credit_note.nothing_left", extra={"invoice": original["number"]})
                    return None
                b = gst.compute_like(original, amount)
                inr = None
                if original["currency"] == "INR":
                    inr = amount
                elif original.get("inr_gross_paise") and original["gross_minor"]:
                    inr = round(original["inr_gross_paise"] * amount / original["gross_minor"])
                number = _next_number(cur, "credit_note", settings.GST_CREDIT_NOTE_PREFIX, fy)
                cur.execute(
                    f"""
                    INSERT INTO tax_documents
                      (doc_type, number, fy, supplied_at, uid, buyer_name, buyer_email,
                       buyer_country, buyer_state_code, provider, provider_payment_id,
                       provider_charge_id, provider_refund_id, original_document_id,
                       description, sac, currency, gross_minor, taxable_minor, cgst_minor,
                       sgst_minor, igst_minor, tax_rate_bp, supply_type, place_of_supply,
                       fx_rate_inr, inr_gross_paise, supplier, evidence)
                    VALUES ('credit_note', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING {_DOC_COLUMNS}
                    """,
                    (number, fy, refunded_at, original["uid"], original["buyer_name"],
                     original["buyer_email"], original["buyer_country"], original["buyer_state_code"],
                     provider, original["provider_payment_id"], original["provider_charge_id"],
                     provider_refund_id, original["id"],
                     f"Refund against invoice {original['number']}: {original['description']}",
                     original["sac"], original["currency"], b.gross, b.taxable, b.cgst, b.sgst,
                     b.igst, b.rate_bp, b.supply_type, b.place_of_supply,
                     original.get("fx_rate_inr"), inr, Json(sup.as_json()),
                     Json(original.get("evidence") or {})),
                )
                row = cur.fetchone()
                if row is None:
                    raise _Duplicate()
                doc = dict(row)
    except _Duplicate:
        return _existing(provider, "provider_refund_id", provider_refund_id, "credit_note")

    logger.info("gst.credit_note.issued", extra={"number": doc["number"], "invoice": original["number"]})
    return doc


# ── provider hooks (never raise) ──────────────────────────────────────────────

def _ts(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _plan_description(plan_id: Optional[str]) -> str:
    name = plan_id or "ECALT"
    if plan_id:
        try:
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT name FROM plan_configs WHERE plan_id = %s", (plan_id,))
                    row = cur.fetchone()
                    if row and row.get("name"):
                        name = row["name"]
        except Exception:
            pass
    return f"ECALT {name} plan: online learning subscription (1 month)"


def on_razorpay_payment(uid: Optional[str], payment: dict, plan_id: Optional[str] = None) -> None:
    """A captured Razorpay payment (order or subscription)."""
    try:
        if not uid or not is_enabled() or payment.get("status") != "captured":
            return
        card = payment.get("card") or {}
        issue_invoice(Purchase(
            uid=uid,
            provider="razorpay",
            provider_payment_id=payment["id"],
            currency=payment.get("currency") or "INR",
            amount_minor=int(payment["amount"]),
            paid_at=_ts(payment.get("created_at")),
            description=_plan_description(plan_id),
            evidence=gst.Evidence(card_country=card.get("country") if isinstance(card, dict) else None),
        ))
    except Exception:
        logger.exception("gst.razorpay_payment_failed", extra={"payment_id": payment.get("id")})


def on_razorpay_payment_event(payment: dict) -> None:
    """Webhook form: find the buyer from the payment, its order or its
    subscription, then issue. Never raises."""
    try:
        if not is_enabled() or payment.get("status") != "captured":
            return
        from app.services.razorpay_service import get_razorpay_client
        uid, plan_id = _razorpay_uid_and_plan(get_razorpay_client(), payment)
        on_razorpay_payment(uid, payment, plan_id)
    except Exception:
        logger.exception("gst.razorpay_payment_event_failed", extra={"payment_id": payment.get("id")})


def on_razorpay_refund(refund: dict) -> None:
    try:
        if not is_enabled() or refund.get("status") not in ("processed", None):
            return
        issue_credit_note(
            "razorpay", refund["id"], int(refund["amount"]), _ts(refund.get("created_at")),
            provider_payment_id=refund["payment_id"],
        )
    except Exception:
        logger.exception("gst.razorpay_refund_failed", extra={"refund_id": refund.get("id")})


def _g(obj, key, default=None):
    """Read a field from a Stripe object or dict."""
    try:
        value = obj.get(key) if hasattr(obj, "get") else getattr(obj, key, default)
    except Exception:
        return default
    return default if value is None else value


def _stripe_charge_for_invoice(stripe, invoice) -> Optional[object]:
    """The charge that paid a Stripe invoice, across API versions (invoice.charge
    in older versions, invoice payments / payment intents in newer ones)."""
    charge = _g(invoice, "charge")
    pi = _g(invoice, "payment_intent")
    if not charge and not pi and hasattr(stripe, "InvoicePayment"):
        try:
            for ip in stripe.InvoicePayment.list(invoice=_g(invoice, "id"), limit=5).data:
                pay = _g(ip, "payment") or {}
                charge = charge or _g(pay, "charge")
                pi = pi or _g(pay, "payment_intent")
        except Exception:
            pass
    if not charge and pi:
        pi_obj = stripe.PaymentIntent.retrieve(pi if isinstance(pi, str) else _g(pi, "id"))
        charge = _g(pi_obj, "latest_charge")
    if not charge:
        return None
    charge_id = charge if isinstance(charge, str) else _g(charge, "id")
    return stripe.Charge.retrieve(charge_id, expand=["balance_transaction"])


def _uid_for_stripe(invoice) -> Optional[str]:
    for path in (("subscription_details", "metadata"),
                 ("parent", "subscription_details", "metadata")):
        node = invoice
        for key in path:
            node = _g(node, key)
        uid = _g(node, "uid") if node else None
        if uid:
            return uid
    sub_id = _g(invoice, "subscription") or _g(_g(_g(invoice, "parent") or {}, "subscription_details") or {}, "subscription")
    customer = _g(invoice, "customer")
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT uid FROM subscriptions WHERE stripe_subscription_id = %s "
                "OR stripe_customer_id = %s LIMIT 1",
                (sub_id if isinstance(sub_id, str) else _g(sub_id, "id"), customer),
            )
            row = cur.fetchone()
            return row["uid"] if row else None


def on_stripe_invoice_paid(invoice, plan_id: Optional[str] = None) -> None:
    try:
        if not is_enabled() or not _g(invoice, "amount_paid"):
            return
        import stripe
        stripe.api_key = settings.STRIPE_SECRET_KEY
        uid = _uid_for_stripe(invoice)
        if not uid:
            logger.warning("gst.stripe_invoice.no_uid", extra={"invoice": _g(invoice, "id")})
            return
        charge = None
        try:
            charge = _stripe_charge_for_invoice(stripe, invoice)
        except Exception:
            logger.warning("gst.stripe_invoice.charge_lookup_failed", extra={"invoice": _g(invoice, "id")})
        billing = _g(_g(_g(charge, "billing_details") or {}, "address") or {}, "country") if charge else None
        billing = billing or _g(_g(invoice, "customer_address") or {}, "country")
        card_country = _g(_g(_g(charge, "payment_method_details") or {}, "card") or {}, "country") if charge else None
        bt = _g(charge, "balance_transaction") if charge else None
        fx, inr = None, None
        if bt and not isinstance(bt, str) and str(_g(bt, "currency", "")).lower() == "inr":
            fx = _g(bt, "exchange_rate")
            inr = _g(bt, "amount")
        if not plan_id:
            try:
                price_id = invoice["lines"]["data"][0]["price"]["id"]
                with get_db() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT plan_id FROM plan_configs WHERE stripe_price_id = %s", (price_id,))
                        row = cur.fetchone()
                        plan_id = row["plan_id"] if row else None
            except Exception:
                plan_id = None
        issue_invoice(Purchase(
            uid=uid,
            provider="stripe",
            provider_payment_id=_g(invoice, "id"),
            provider_charge_id=_g(charge, "id") if charge else None,
            currency=str(_g(invoice, "currency", "usd")).upper(),
            amount_minor=int(_g(invoice, "amount_paid")),
            paid_at=_ts(_g(_g(invoice, "status_transitions") or {}, "paid_at") or _g(invoice, "created")),
            description=_plan_description(plan_id),
            evidence=gst.Evidence(billing_country=billing, card_country=card_country),
            fx_rate_inr=fx,
            inr_gross_paise=inr,
        ))
    except Exception:
        logger.exception("gst.stripe_invoice_failed", extra={"invoice": _g(invoice, "id")})


def on_stripe_refund(refund) -> None:
    try:
        if not is_enabled() or _g(refund, "status") not in ("succeeded", "pending"):
            return
        issue_credit_note(
            "stripe", _g(refund, "id"), int(_g(refund, "amount")), _ts(_g(refund, "created")),
            provider_charge_id=_g(refund, "charge"),
        )
    except Exception:
        logger.exception("gst.stripe_refund_failed", extra={"refund": _g(refund, "id")})


def on_stripe_charge_refunded(charge) -> None:
    """charge.refunded: issue a credit note for each refund on the charge."""
    try:
        if not is_enabled():
            return
        import stripe
        stripe.api_key = settings.STRIPE_SECRET_KEY
        for refund in stripe.Refund.list(charge=_g(charge, "id"), limit=100).auto_paging_iter():
            on_stripe_refund(refund)
    except Exception:
        logger.exception("gst.stripe_charge_refunded_failed", extra={"charge": _g(charge, "id")})


# ── backfill ──────────────────────────────────────────────────────────────────

def _razorpay_uid_and_plan(client, payment: dict) -> tuple[Optional[str], Optional[str]]:
    """Buyer and plan of a Razorpay payment. (None, None) for anything that is
    not a sale, such as the parental card check (refunded at once)."""
    from app.services.razorpay_service import CARD_CHECK_PURPOSE
    notes = payment.get("notes") if isinstance(payment.get("notes"), dict) else {}
    if notes.get("purpose") == CARD_CHECK_PURPOSE:
        return None, None
    if notes.get("uid"):
        return notes["uid"], notes.get("plan_id")
    try:
        if payment.get("order_id"):
            order = client.order.fetch(payment["order_id"])
            n = order.get("notes") if isinstance(order.get("notes"), dict) else {}
            if n.get("purpose") == CARD_CHECK_PURPOSE:
                return None, None
            if n.get("uid"):
                return n["uid"], n.get("plan_id")
        if payment.get("invoice_id"):
            inv = client.invoice.fetch(payment["invoice_id"])
            if inv.get("subscription_id"):
                sub = client.subscription.fetch(inv["subscription_id"])
                n = sub.get("notes") if isinstance(sub.get("notes"), dict) else {}
                return n.get("uid"), n.get("plan_id")
    except Exception:
        logger.warning("gst.backfill.razorpay_lookup_failed", extra={"payment_id": payment.get("id")})
    return None, None


def backfill(days: int = 3) -> dict:
    """Issue any invoice or credit note missing for the last `days` days."""
    counts = {"razorpay_payments": 0, "razorpay_refunds": 0, "stripe_invoices": 0, "stripe_refunds": 0,
              "errors": []}
    if not is_enabled():
        return counts
    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())

    if settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET:
        try:
            from app.services.razorpay_service import get_razorpay_client
            client = get_razorpay_client()
            skip = 0
            while True:
                page = client.payment.all({"from": since, "count": 100, "skip": skip}).get("items", [])
                for p in page:
                    if p.get("status") == "captured":
                        uid, plan_id = _razorpay_uid_and_plan(client, p)
                        on_razorpay_payment(uid, p, plan_id)
                        counts["razorpay_payments"] += 1
                if len(page) < 100:
                    break
                skip += 100
            skip = 0
            while True:
                page = client.refund.all({"from": since, "count": 100, "skip": skip}).get("items", [])
                for r in page:
                    if r.get("status") == "processed":
                        on_razorpay_refund(r)
                        counts["razorpay_refunds"] += 1
                if len(page) < 100:
                    break
                skip += 100
        except Exception as e:
            logger.exception("gst.backfill.razorpay_failed")
            counts["errors"].append(f"razorpay: {type(e).__name__}: {e}"[:200])

    if settings.STRIPE_SECRET_KEY:
        try:
            import stripe
            stripe.api_key = settings.STRIPE_SECRET_KEY
            for inv in stripe.Invoice.list(status="paid", created={"gte": since}, limit=100).auto_paging_iter():
                on_stripe_invoice_paid(inv)
                counts["stripe_invoices"] += 1
            for ref in stripe.Refund.list(created={"gte": since}, limit=100).auto_paging_iter():
                on_stripe_refund(ref)
                counts["stripe_refunds"] += 1
        except Exception as e:
            logger.exception("gst.backfill.stripe_failed")
            counts["errors"].append(f"stripe: {type(e).__name__}: {e}"[:200])

    if counts["errors"]:
        logger.error("gst.backfill.incomplete", extra={"errors": counts["errors"]})
    else:
        logger.info("gst.backfill.done", extra={k: v for k, v in counts.items() if k != "errors"})
    return counts


# ── reads and reports ─────────────────────────────────────────────────────────

def list_for_user(uid: str) -> list[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, doc_type, number, issued_at, supplied_at, description, currency, "
                "gross_minor, taxable_minor, cgst_minor, sgst_minor, igst_minor, supply_type, "
                "original_document_id FROM tax_documents WHERE uid = %s ORDER BY issued_at DESC",
                (uid,),
            )
            return [dict(r) for r in cur.fetchall()]


def get_document(doc_id: str) -> Optional[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {_DOC_COLUMNS} FROM tax_documents WHERE id = %s", (doc_id,))
            row = cur.fetchone()
            if not row:
                return None
            doc = dict(row)
            if doc["original_document_id"]:
                cur.execute("SELECT number, issued_at FROM tax_documents WHERE id = %s",
                            (doc["original_document_id"],))
                orig = cur.fetchone()
                doc["original_number"] = orig["number"] if orig else None
                doc["original_issued_at"] = orig["issued_at"] if orig else None
            return doc


def documents_between(start: date, end: date) -> list[dict]:
    """Documents supplied in [start, end) by IST date."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM tax_documents "
                "WHERE (supplied_at AT TIME ZONE 'Asia/Kolkata')::date >= %s "
                "AND (supplied_at AT TIME ZONE 'Asia/Kolkata')::date < %s "
                "ORDER BY doc_type, number",
                (start, end),
            )
            return [dict(r) for r in cur.fetchall()]


def _rupees(paise: Optional[int]) -> str:
    return "" if paise is None else f"{paise / 100:.2f}"


def _sign(doc: dict) -> int:
    return -1 if doc["doc_type"] == "credit_note" else 1


def _inr(doc: dict, minor: int) -> Optional[int]:
    """Value in INR paise for reporting."""
    if doc["currency"] == "INR":
        return minor
    if doc.get("inr_gross_paise") and doc["gross_minor"]:
        return round(doc["inr_gross_paise"] * minor / doc["gross_minor"])
    if doc.get("fx_rate_inr"):
        return round(float(doc["fx_rate_inr"]) * minor)
    return None


def report_csv(kind: str, docs: Iterable[dict]) -> str:
    """CSV for the CA. kind: register | b2cs | exports."""
    docs = list(docs)
    out = io.StringIO()
    w = csv.writer(out)
    if kind == "register":
        w.writerow(["type", "number", "date_ist", "original_invoice", "uid", "buyer_name",
                    "supply_type", "place_of_supply", "currency", "gross", "taxable", "cgst",
                    "sgst_or_utgst", "igst", "rate_pct", "gross_inr", "fx_rate_inr",
                    "provider", "provider_payment_id", "provider_refund_id"])
        numbers = {d["id"]: d["number"] for d in docs}
        for d in docs:
            w.writerow([
                d["doc_type"], d["number"], d["supplied_at"].astimezone(gst.IST).date().isoformat(),
                numbers.get(d["original_document_id"], d["original_document_id"] or ""),
                d["uid"], d["buyer_name"] or "", d["supply_type"], d["place_of_supply"],
                d["currency"], d["gross_minor"] / 100, d["taxable_minor"] / 100,
                d["cgst_minor"] / 100, d["sgst_minor"] / 100, d["igst_minor"] / 100,
                d["tax_rate_bp"] / 100, _rupees(_inr(d, d["gross_minor"])),
                d["fx_rate_inr"] or "", d["provider"], d["provider_payment_id"],
                d["provider_refund_id"] or "",
            ])
    elif kind == "b2cs":
        # GSTR-1 B2C (small): domestic supplies net of credit notes, by place of supply and rate.
        totals: dict[tuple, list[int]] = {}
        for d in docs:
            if d["supply_type"].startswith("export"):
                continue
            key = (d["place_of_supply"], d["supply_type"], d["tax_rate_bp"])
            t = totals.setdefault(key, [0, 0, 0, 0])
            s = _sign(d)
            t[0] += s * d["taxable_minor"]
            t[1] += s * d["cgst_minor"]
            t[2] += s * d["sgst_minor"]
            t[3] += s * d["igst_minor"]
        w.writerow(["place_of_supply", "state", "supply_type", "rate_pct", "taxable_inr",
                    "cgst_inr", "sgst_or_utgst_inr", "igst_inr"])
        for (pos, supply, rate), t in sorted(totals.items()):
            w.writerow([pos, gst.STATE_NAMES.get(pos, ""), supply, rate / 100,
                        _rupees(t[0]), _rupees(t[1]), _rupees(t[2]), _rupees(t[3])])
    elif kind == "exports":
        # GSTR-1 table 6A (exports) and credit notes against exports.
        w.writerow(["type", "number", "date_ist", "export_type", "country", "currency",
                    "value", "value_inr", "fx_rate_inr", "igst", "igst_inr", "lut_arn"])
        for d in docs:
            if not d["supply_type"].startswith("export"):
                continue
            w.writerow([
                d["doc_type"], d["number"], d["supplied_at"].astimezone(gst.IST).date().isoformat(),
                "WOPAY" if d["supply_type"] == "export_lut" else "WPAY",
                d["place_of_supply"], d["currency"], d["gross_minor"] / 100,
                _rupees(_inr(d, d["gross_minor"])), d["fx_rate_inr"] or "",
                d["igst_minor"] / 100, _rupees(_inr(d, d["igst_minor"])),
                (d["supplier"] or {}).get("lut_arn", ""),
            ])
    else:
        raise ValueError(f"unknown report {kind!r}")
    return out.getvalue()
