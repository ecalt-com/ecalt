import hashlib
import hmac
import logging
import time

from app.core.config import settings

logger = logging.getLogger(__name__)


def _idempotency_key(*parts: str) -> str:
    """Deterministic key scoped to a 10-minute window — retries within the window hit the same object."""
    window = int(time.time()) // 600
    raw = ":".join(parts) + f":{window}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


CARD_CHECK_PURPOSE = "consent_verification"


def razorpay_for_everyone() -> bool:
    """PAYMENT_GATEWAY=razorpay: Razorpay takes every payment, Stripe is unused."""
    return (settings.PAYMENT_GATEWAY or "").strip().lower() == "razorpay"


def provision_razorpay_plan(plan_id: str, name: str, amount_paise: int, currency: str = "INR") -> str:
    """
    Creates a Razorpay Plan for a subscription tier. Called once per plan from the
    admin panel. Returns the Razorpay plan_id ("plan_XXXX"). `amount_paise` is in
    the currency's smallest unit (paise for INR, cents for USD); a plan has one
    currency, so USD needs its own plan (and Razorpay international payments).

    Requires the Razorpay account to have Subscriptions enabled (Dashboard → Settings).
    """
    import razorpay as _rzp
    client = get_razorpay_client()
    try:
        plan = client.plan.create({
            "period": "monthly",
            "interval": 1,
            "item": {
                "name": name,
                "amount": amount_paise,
                "currency": currency,
            },
            "notes": {"plan_id": plan_id, "app": "ecalt", "currency": currency},
        })
    except (_rzp.errors.BadRequestError, _rzp.errors.ServerError) as e:
        logger.error("razorpay.provision.error plan_id=%s error=%s", plan_id, e)
        err_str = str(e).lower()
        # ServerError (5xx) on plan creation almost always means Subscriptions is not
        # activated; Razorpay returns an empty body so str(e) is "".
        if isinstance(e, _rzp.errors.ServerError) or any(
            kw in err_str for kw in ("subscription", "feature", "not been activated")
        ):
            raise ValueError(
                "Razorpay Subscriptions are not enabled on this account. "
                "Activate it once at: Dashboard → Settings → Subscriptions. "
                "There is no API to enable this — it is a one-time dashboard action."
            ) from e
        raise ValueError(f"Razorpay error: {e}") from e
    logger.info("razorpay.provision: created plan %s for %s", plan["id"], plan_id)
    return plan["id"]


def create_razorpay_subscription(razorpay_plan_id: str, uid: str, plan_id: str) -> dict:
    """
    Creates a Razorpay Subscription for a user linked to the given plan.
    total_count=12 gives a 12-month cycle; set to 0 for indefinite where supported.
    Returns the full subscription dict (id is "sub_XXXX").
    """
    client = get_razorpay_client()
    subscription = client.subscription.create(
        {
            "plan_id": razorpay_plan_id,
            "total_count": 12,
            "notes": {"uid": uid, "plan_id": plan_id},
        },
        headers={"X-Razorpay-Idempotency-Key": _idempotency_key(uid, plan_id)},
    )
    logger.info(
        "razorpay.subscription: created %s for uid=%s plan=%s",
        subscription["id"], uid, plan_id,
    )
    return subscription


def get_razorpay_client():
    import razorpay
    return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))


def create_razorpay_order(amount_paise: int, plan_id: str, uid: str, currency: str = "INR") -> dict:
    """Create a Razorpay order. Returns order dict with id, amount, currency.
    `amount_paise` is in the currency's smallest unit."""
    client = get_razorpay_client()
    order = client.order.create(
        {
            "amount": amount_paise,
            "currency": currency,
            "receipt": f"ecalt_{plan_id}_{uid[:8]}",
            "notes": {"uid": uid, "plan_id": plan_id},
        },
        headers={"X-Razorpay-Idempotency-Key": _idempotency_key(uid, plan_id, str(amount_paise), currency)},
    )
    return order


def create_card_check_order(uid: str, child_uid: str, country: str) -> dict:
    """Order for the parental card check: INR 1 in India, USD 1 elsewhere,
    refunded as soon as it is confirmed. The notes carry no plan, so the order
    can never grant a plan or produce a tax invoice."""
    india = (country or "").upper() == "IN"
    currency = "INR" if india else "USD"
    amount = settings.CARD_CHECK_AMOUNT_INR_PAISE if india else settings.CARD_CHECK_AMOUNT_USD_CENTS
    client = get_razorpay_client()
    return client.order.create(
        {
            "amount": amount,
            "currency": currency,
            "receipt": f"ecalt_verify_{child_uid[-12:]}",
            "notes": {"uid": uid, "child_uid": child_uid, "purpose": CARD_CHECK_PURPOSE},
        },
        headers={"X-Razorpay-Idempotency-Key": _idempotency_key(uid, child_uid, CARD_CHECK_PURPOSE, currency)},
    )


def verify_razorpay_signature(ref_id: str, payment_id: str, signature: str) -> bool:
    """Verify Razorpay payment signature.

    Message format differs by flow (per Razorpay SDK utility.py):
      order flow:        "{order_id}|{payment_id}"
      subscription flow: "{payment_id}|{subscription_id}"  ← reversed
    """
    if ref_id.startswith("sub_"):
        message = f"{payment_id}|{ref_id}"
    else:
        message = f"{ref_id}|{payment_id}"

    expected = hmac.new(
        settings.RAZORPAY_KEY_SECRET.encode(),
        message.encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_webhook_signature(payload: bytes, signature: str) -> bool:
    """Verify Razorpay webhook signature."""
    expected = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode(),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


_CAPTURE_WAIT_SECONDS = 8.0
_CAPTURE_POLL_SECONDS = 1.0


class PurchaseVerificationError(Exception):
    """A Razorpay purchase could not be confirmed. `status` is the HTTP status to return."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _notes(entity: dict) -> dict:
    notes = entity.get("notes") or {}
    return notes if isinstance(notes, dict) else {}


def resolve_verified_plan(
    uid: str,
    payment_id: str,
    order_id: str | None = None,
    subscription_id: str | None = None,
) -> str:
    """resolve_verified_purchase, returning only the plan id."""
    return resolve_verified_purchase(uid, payment_id, order_id, subscription_id)[0]


def resolve_verified_purchase(
    uid: str,
    payment_id: str,
    order_id: str | None = None,
    subscription_id: str | None = None,
) -> tuple[str, dict]:
    """Confirm with Razorpay that `payment_id` is captured money for `uid`, and return
    the plan the purchase was created for and the captured payment.

    The plan comes from the notes our server wrote on the order or subscription
    when it was created, never from the browser. Call only after the checkout
    signature has been verified.
    """
    client = get_razorpay_client()
    try:
        payment = client.payment.fetch(payment_id)
        if subscription_id:
            parent = client.subscription.fetch(subscription_id)
        else:
            parent = client.order.fetch(order_id)
    except Exception as e:
        logger.error("razorpay.verify.fetch_failed payment_id=%s error=%s", payment_id, type(e).__name__)
        raise PurchaseVerificationError(503, "Could not verify payment status with Razorpay") from e

    # Auto-capture usually lands 2-3 s after the payment is created, and the
    # Checkout success handler can fire inside that gap. Re-check briefly
    # before telling a parent who has paid that it failed.
    waited = 0.0
    while payment.get("status") == "authorized" and waited < _CAPTURE_WAIT_SECONDS:
        time.sleep(_CAPTURE_POLL_SECONDS)
        waited += _CAPTURE_POLL_SECONDS
        try:
            payment = client.payment.fetch(payment_id)
        except Exception:
            break

    if payment.get("status") != "captured":
        raise PurchaseVerificationError(402, "Payment not yet captured")

    if not subscription_id:
        if payment.get("order_id") != order_id:
            raise PurchaseVerificationError(400, "Payment and order ID mismatch")
        if payment.get("amount") != parent.get("amount") or payment.get("currency") != parent.get("currency"):
            logger.error(
                "razorpay.verify.amount_mismatch payment_id=%s order_id=%s", payment_id, order_id
            )
            raise PurchaseVerificationError(400, "Payment amount does not match the order")

    notes = _notes(parent)
    if notes.get("uid") != uid:
        logger.warning(
            "razorpay.verify.uid_mismatch uid=%s ref=%s", uid, subscription_id or order_id
        )
        raise PurchaseVerificationError(403, "This payment belongs to a different account")

    plan_id = notes.get("plan_id")
    if not plan_id:
        logger.error("razorpay.verify.no_plan ref=%s", subscription_id or order_id)
        raise PurchaseVerificationError(400, "Purchase has no plan attached")
    return plan_id, payment



def confirm_card_check(uid: str, child_uid: str, order_id: str, payment_id: str) -> dict:
    """Confirm a parental card check: the payment is captured, belongs to the
    order, and the order was made for this parent and child. Refunds it, and
    returns {"payment_id", "amount", "currency", "refund_id"|None,
    "card_country"}. Call only after the checkout signature is verified."""
    client = get_razorpay_client()
    try:
        payment = client.payment.fetch(payment_id)
        order = client.order.fetch(order_id)
    except Exception as e:
        logger.error("razorpay.card_check.fetch_failed payment_id=%s error=%s", payment_id, type(e).__name__)
        raise PurchaseVerificationError(503, "Could not verify the card with Razorpay") from e

    waited = 0.0
    while payment.get("status") == "authorized" and waited < _CAPTURE_WAIT_SECONDS:
        time.sleep(_CAPTURE_POLL_SECONDS)
        waited += _CAPTURE_POLL_SECONDS
        try:
            payment = client.payment.fetch(payment_id)
        except Exception:
            break

    if payment.get("order_id") != order_id:
        raise PurchaseVerificationError(400, "Payment and order ID mismatch")
    notes = _notes(order)
    if (notes.get("purpose") != CARD_CHECK_PURPOSE or notes.get("uid") != uid
            or notes.get("child_uid") != child_uid):
        logger.warning("razorpay.card_check.mismatch uid=%s order_id=%s", uid, order_id)
        raise PurchaseVerificationError(403, "This verification is not yours")
    if payment.get("status") not in ("captured", "refunded"):
        raise PurchaseVerificationError(402, "The card check was not completed")

    refund_id = None
    if payment.get("status") == "captured":
        try:
            refund = client.payment.refund(payment_id, {
                "amount": payment.get("amount"),
                "notes": {"purpose": CARD_CHECK_PURPOSE},
            })
            refund_id = refund.get("id")
        except Exception as e:
            # The check itself succeeded; a failed refund is retried by hand from
            # the dashboard. Log loudly so support sees it.
            logger.error("razorpay.card_check.refund_failed payment_id=%s error=%s",
                         payment_id, type(e).__name__)
    card = payment.get("card") if isinstance(payment.get("card"), dict) else {}
    return {
        "payment_id": payment_id,
        "amount": payment.get("amount"),
        "currency": payment.get("currency"),
        "refund_id": refund_id,
        "card_country": card.get("country"),
    }
