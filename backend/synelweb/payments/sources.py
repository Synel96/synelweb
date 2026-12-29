"""What a payment belongs to: each part of the site that asks for money has one.

merengo/card.py registers the one of the Merengő orders; a payment made in the
admin has the plain one of Synelweb below.
"""

import logging
import threading

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction

from crm import push

from .models import Payment

logger = logging.getLogger(__name__)

_sources = {}


def register(name, source):
    _sources[name] = source


def source_of(payment):
    return _sources[payment.source]


class Source:
    def page(self, payment):
        """The page of the site where it can be seen and paid; empty if there is none yet."""
        raise NotImplementedError

    def language(self, payment):
        """Of Stripe's page."""
        return "hu"

    def payable(self, payment):
        """Whether it can still be paid, as far as the source is concerned."""
        return True

    def email(self, payment):
        return payment.customer_email

    def received(self, payment):
        """The money is here. Runs in the transaction that notes it: failing makes
        Stripe tell us again later, so slow or fragile things belong in `after_commit`."""


def link(payment):
    """Where the customer can pay it, or an empty string while the site has no page for it."""
    page = source_of(payment).page(payment)
    return f"{page}?id={payment.public_id}" if page else ""


def after_commit(call, *args):
    def run():
        try:
            call(*args)
        except Exception:  # noqa: BLE001 - the payment itself is already noted
            logger.exception("%s failed after a payment", getattr(call, "__name__", call))

    transaction.on_commit(lambda: threading.Thread(target=run, daemon=True).start())


def tell_owner(subject, body, url):
    """A push notification and an e-mail to us; one failing does not stop the other."""
    try:
        push.send({"title": subject, "body": body, "url": url, "tag": subject}, push.quote_subscriptions())
    except Exception:  # noqa: BLE001
        logger.exception("Push notification about a payment failed")
    if settings.QUOTE_NOTIFY_EMAIL and settings.EMAIL_HOST:
        EmailMessage(subject=subject, body=body, to=[settings.QUOTE_NOTIFY_EMAIL]).send(fail_silently=False)


class SynelwebSource(Source):
    def page(self, payment):
        return settings.SYNELWEB_PAYMENT_PAGE

    def received(self, payment):
        amount = f"{payment.amount:,}".replace(",", "\u00a0")
        who = payment.customer_name or payment.customer_email or "-"
        test = "" if payment.live else " (TESZT, nem valódi pénz)"
        after_commit(
            tell_owner, f"Kártyás fizetés érkezett{test}", f"{who}: {payment.title}, {amount} Ft", "/"
        )


register(Payment.Source.SYNELWEB, SynelwebSource())
