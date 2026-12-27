"""Tells the customers in time that their memory is about to go offline.

The terms on merengo.eu promise a letter at least 30 days before the two years are
over; the same goes for an extension. It goes out 45 days before, so a mailbox that is down for days does no harm.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from crm import push

from . import emails
from .models import ONLINE_YEARS, Order
from .notifications import crm_path

logger = logging.getLogger(__name__)

WARN_BEFORE = timedelta(days=45)


def warn():
    """Returns how many letters went out; a failed one is tried again the next day."""
    # Those who may be due, roughly; the exact day is worked out for each.
    about = timezone.now() - timedelta(days=ONLINE_YEARS * 365) + WARN_BEFORE
    due = Order.objects.filter(
        Q(extended_until=None) | Q(extended_until__lte=timezone.now() + WARN_BEFORE),
        status=Order.Status.DELIVERED,
        expiry_warned_at=None,
        finished_at__lt=about,
    ).values_list("pk", flat=True)
    return sum(_warn(pk) for pk in list(due))


@transaction.atomic
def _warn(pk):
    order = Order.objects.select_for_update().filter(pk=pk, expiry_warned_at=None).first()
    now = timezone.now()
    if order is None or order.status != Order.Status.DELIVERED:
        return False
    if order.online_until() - WARN_BEFORE > now:
        return False
    order.expiry_warned_at = now
    try:
        sent = emails.send_expiry(order)
    except Exception:  # noqa: BLE001
        logger.exception("The letter about the end of Merengő order %s failed", pk)
        sent = False
    else:
        if not sent:
            logger.error("The letter about the end of Merengő order %s has not gone out", pk)
    if sent:
        order.save(update_fields=["expiry_warned_at"])
    _tell_us(order, sent)
    return sent


def _tell_us(order, sent):
    until = emails.day(order.online_until().astimezone(emails.BUDAPEST))
    told = f"Lejár: {until}. A vevőnek megírtuk." if sent else "A vevőnek szóló levél nem ment el."
    payload = {
        "title": f"Lejár egy Merengő-emlék ({order.number})",
        "body": f"{order.name} · {told}",
        "url": crm_path(order),
        "tag": f"merengo-expiry-{order.pk}",
    }
    try:
        push.send(payload, push.quote_subscriptions())
    except Exception:  # noqa: BLE001 - the letter has gone out either way
        logger.exception("Could not notify us of the end of Merengő order %s", order.pk)
