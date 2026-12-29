"""Paying for a Merengő order by card: a payment of the payments app for each offer."""

from datetime import datetime, time, timedelta

from django.conf import settings
from django.utils import timezone

from payments import checkout, sources
from payments.models import Payment

from . import emails
from .models import Order
from .notifications import crm_path
from .prices import forints
from .translations import translate

# Stripe takes no less.
LEAST = 175


def is_open():
    return settings.MERENGO_CARD_PAYMENT and checkout.is_configured()


def payments_of(order):
    return Payment.objects.filter(source=Payment.Source.MERENGO, source_id=order.pk)


def ask(order):
    """What the letter of the offer links to."""
    last_day = timezone.now().astimezone(emails.BUDAPEST) + timedelta(days=emails.PAY_DAYS)
    return Payment.objects.create(
        source=Payment.Source.MERENGO,
        source_id=order.pk,
        title=translate(order.language, "3D emlék ({number})").format(number=order.number),
        description=translate(order.language, "Elkészül: {ready}.").format(ready=emails.ready(order)),
        amount=order.final_price,
        # The offer stands until the end of the day that the letter names.
        expires_at=datetime.combine(last_day.date() + timedelta(days=1), time(), emails.BUDAPEST),
    )


class MerengoSource(sources.Source):
    def page(self, payment):
        return settings.MERENGO_SITE_URL + emails.PAGES["payment"][self.language(payment)]

    def language(self, payment):
        return Order.objects.values_list("language", flat=True).filter(pk=payment.source_id).first() or "hu"

    def payable(self, payment):
        return (
            settings.MERENGO_CARD_PAYMENT
            and Order.objects.filter(pk=payment.source_id, status=Order.Status.AWAITING).exists()
        )

    def email(self, payment):
        return Order.objects.values_list("email", flat=True).filter(pk=payment.source_id).first()

    def received(self, payment):
        from .offers import confirm_payment, mark_paid

        order = Order.objects.select_for_update().filter(pk=payment.source_id).first()
        number = order.number if order else payment.title
        path = crm_path(order) if order else "/merengo"
        about = f"{number}, {forints(payment.amount)}" + ("" if payment.live else " (TESZT, nem valódi pénz)")
        if order is None or order.status != Order.Status.AWAITING or order.final_price != payment.amount:
            # Paid by transfer too, cancelled, or offered anew while they were at Stripe.
            sources.after_commit(
                sources.tell_owner,
                "Merengő: ellenőrizd a kártyás fizetést!",
                f"{about}. A rendelés már nem erre a fizetésre várt. Ha nem jár érte semmi, "
                f"a Stripe felületén térítsd vissza: {payment.intent_id}",
                path,
            )
            return
        mark_paid(order, Order.Payment.CARD)
        # An offer sent again meanwhile must not be paid as well.
        sources.after_commit(checkout.cancel, payments_of(order))
        sources.after_commit(confirm_payment, order)
        sources.after_commit(sources.tell_owner, "Merengő: kifizették kártyával", f"{about}. Küldd el a számlát!", path)


sources.register(Payment.Source.MERENGO, MerengoSource())
