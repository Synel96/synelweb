import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from quotes.models import QuoteRequest

from .push import notify_new_quote
from .quotes import import_quote

logger = logging.getLogger(__name__)


@receiver(post_save, sender=QuoteRequest)
def quote_created(sender, instance, created, **kwargs):
    if not created:
        return

    def run():
        try:
            deal_id = import_quote(instance)
        except Exception:  # never break the contact form; the next CRM load retries
            logger.exception("Importing quote request %s into the CRM failed", instance.pk)
            return
        if deal_id:
            try:
                notify_new_quote(instance, deal_id)
            except Exception:  # noqa: BLE001 - the request is saved either way
                logger.exception("Push notification for quote request %s failed", instance.pk)

    transaction.on_commit(run)
