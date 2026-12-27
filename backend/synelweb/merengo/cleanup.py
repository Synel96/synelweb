"""Deletes the customers' files once they are not needed any more.

- finished orders (delivered or cancelled): the files after MERENGO_KEEP_DAYS,
  except those that a delivered gift shows
- a delivered order with its texts and its gift: when its two years online are over,
  but never before the customer was told (see expiry.py)
- a cancelled one: after MERENGO_FORGET_DAYS
- drafts that were never sent in: everything, a day after they expire
- withdrawals: after five years, when no claim can be made any more
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from . import storage
from .models import GiftFile, Order, Withdrawal

logger = logging.getLogger(__name__)

WITHDRAWAL_DAYS = 5 * 365


def delete_files(order):
    gift = getattr(order, "gift", None) if order.status == Order.Status.DELIVERED else None
    kept = order.files.filter(pk__in=gift.files() if gift else [])
    made = list(gift.models().values()) if gift else []
    if kept or made:
        storage.delete_others(order, [file.cloud_id for file in [*kept, *made]])
        order.files.exclude(pk__in=[file.pk for file in kept]).delete()
    else:
        storage.delete_all(order)
        order.files.all().delete()
        GiftFile.objects.filter(gift__order=order).delete()
    order.files_deleted_at = timezone.now()
    order.save(update_fields=["files_deleted_at"])


def clean():
    """Returns how many were cleaned; a failed one is tried again next time."""
    now = timezone.now()
    finished = Order.objects.filter(
        status__in=Order.FINISHED,
        finished_at__lt=now - timedelta(days=settings.MERENGO_KEEP_DAYS),
        files_deleted_at=None,
    )
    drafts = Order.objects.filter(
        status=Order.Status.DRAFT,
        # Never one that was sent in, whatever its status was set to since.
        submitted_at=None,
        created_at__lt=now - timedelta(days=settings.MERENGO_DRAFT_DAYS + 1),
    )
    cancelled = Order.objects.filter(
        status=Order.Status.CANCELLED,
        finished_at__lt=now - timedelta(days=settings.MERENGO_FORGET_DAYS),
    ).exclude(files_deleted_at=None)
    warned = Order.objects.filter(status=Order.Status.DELIVERED).exclude(
        Q(expiry_warned_at=None) | Q(files_deleted_at=None)
    )
    expired = [order.pk for order in warned if order.online_until() <= now]
    old = Withdrawal.objects.filter(created_at__lt=now - timedelta(days=WITHDRAWAL_DAYS))
    cleaned = old.count()
    old.delete()
    for order in Order.objects.filter(Q(pk__in=expired) | Q(pk__in=cancelled)):
        try:
            if order.files.exists() or GiftFile.objects.filter(gift__order=order).exists():
                storage.delete_all(order)
            order.delete()
            cleaned += 1
        except Exception:  # noqa: BLE001
            logger.exception("Could not forget Merengő order %s", order.pk)
    for order in [*finished, *drafts]:
        try:
            delete_files(order)
            if order.status == Order.Status.DRAFT:
                order.delete()
            cleaned += 1
        except Exception:  # noqa: BLE001
            logger.exception("Could not clean Merengő order %s", order.pk)
    return cleaned
