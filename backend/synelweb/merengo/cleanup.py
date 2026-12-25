"""Deletes the customers' files once they are not needed any more.

- finished orders (delivered or cancelled): the files after MERENGO_KEEP_DAYS,
  the order with its texts after MERENGO_FORGET_DAYS
- drafts that were never sent in: everything, a day after they expire
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from . import storage
from .models import Order

logger = logging.getLogger(__name__)


def delete_files(order):
    storage.delete_all(order)
    order.files.all().delete()
    order.files_deleted_at = timezone.now()
    order.save(update_fields=["files_deleted_at"])


def clean():
    """Returns how many orders were cleaned; a failed one is tried again next time."""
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
    forgotten = Order.objects.filter(
        status__in=Order.FINISHED,
        finished_at__lt=now - timedelta(days=settings.MERENGO_FORGET_DAYS),
    ).exclude(files_deleted_at=None)
    cleaned = forgotten.count()
    forgotten.delete()
    for order in [*finished, *drafts]:
        try:
            delete_files(order)
            if order.status == Order.Status.DRAFT:
                order.delete()
            cleaned += 1
        except Exception:  # noqa: BLE001
            logger.exception("Could not clean Merengő order %s", order.pk)
    return cleaned
