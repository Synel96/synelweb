"""Stripe Checkout: opening its payment page, closing it, and hearing that it was paid."""

import logging
from datetime import timedelta

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Payment
from .sources import link, source_of

logger = logging.getLogger(__name__)

# Stripe allows between 30 minutes and 24 hours.
SHORTEST, LONGEST = timedelta(minutes=31), timedelta(hours=23)


class NotPayable(Exception):
    """It has been paid, withdrawn, or its deadline is over."""


class Unavailable(Exception):
    """Card payment is not set up."""


def is_configured():
    # Without the webhook secret we would take money and never hear about it.
    return bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_WEBHOOK_SECRET)


def sessions():
    client = stripe.StripeClient(
        settings.STRIPE_SECRET_KEY,
        max_network_retries=1,
        http_client=stripe.RequestsClient(timeout=10),
    )
    return client.v1.checkout.sessions


def payable(payment):
    return payment.status == Payment.Status.OPEN and not payment.expired and source_of(payment).payable(payment)


def open_page(payment):
    """The address of Stripe's page where it can be paid.

    The one opened before is given again while it works, so pressing twice, or on
    two devices, cannot charge anyone twice.
    """
    if not is_configured() or not link(payment):
        raise Unavailable
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if not payable(payment):
            raise NotPayable
        if payment.session_id:
            session = sessions().retrieve(payment.session_id)
            if session.status == "open":
                return session.url
            if session.status == "complete":
                # Paid; the webhook is on its way.
                raise NotPayable
        session = sessions().create(params=_page_of(payment))
        payment.session_id = session.id
        payment.save(update_fields=["session_id"])
        return session.url


def _page_of(payment):
    now = timezone.now()
    until = min(payment.expires_at or now + LONGEST, now + LONGEST)
    product = {"name": payment.title}
    if payment.description:
        product["description"] = payment.description
    known = {"payment": str(payment.public_id)}
    params = {
        "mode": "payment",
        "allowed_payment_method_types": ["card"],  # Apple Pay and Google Pay come with it
        "locale": source_of(payment).language(payment),
        "line_items": [
            {
                "quantity": 1,
                # Stripe counts forints in hundredths.
                "price_data": {"currency": "huf", "unit_amount": payment.amount * 100, "product_data": product},
            }
        ],
        "client_reference_id": str(payment.public_id),
        "metadata": known,
        "payment_intent_data": {"description": payment.title, "metadata": known},
        "success_url": f"{link(payment)}&fizetve=1",
        "cancel_url": link(payment),
        "expires_at": int(max(until, now + SHORTEST).timestamp()),
    }
    email = source_of(payment).email(payment)
    if email:
        params["customer_email"] = email
    return params


def cancel(payments):
    """Withdraws those not paid yet, and closes their pages at Stripe.

    Call it outside a transaction: it waits for Stripe.
    """
    for pk in payments.filter(status=Payment.Status.OPEN).values_list("pk", flat=True):
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=pk)
            if payment.status != Payment.Status.OPEN:
                continue
            payment.status = Payment.Status.CANCELLED
            payment.save(update_fields=["status"])
        if payment.session_id and is_configured():
            try:
                sessions().expire(payment.session_id)
            except stripe.InvalidRequestError:
                pass  # over already; if it was paid, the webhook tells
            except stripe.StripeError:
                logger.exception("Could not close the Stripe page of payment %s", payment.pk)


@transaction.atomic
def note_paid(session, live):
    """Notes what Stripe says is paid; hearing it twice changes nothing."""
    public_id = (session.get("metadata") or {}).get("payment")
    if not public_id:
        return  # not ours, e.g. a payment link made in the Stripe dashboard
    payment = Payment.objects.select_for_update().filter(public_id=public_id).first()
    if payment is None:
        logger.error("Stripe reports a payment that is not known here: %s", public_id)
        return
    if payment.status == Payment.Status.PAID:
        return
    # Even if it was withdrawn in the meantime: the money is here, the source decides.
    payment.status, payment.paid_at, payment.live = Payment.Status.PAID, timezone.now(), live
    payment.session_id, payment.intent_id = session["id"], session.get("payment_intent") or ""
    payment.save()
    source_of(payment).received(payment)
