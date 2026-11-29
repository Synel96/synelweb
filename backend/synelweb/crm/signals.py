import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from quotes.models import QuoteRequest

from .quotes import import_quote

logger = logging.getLogger(__name__)


@receiver(post_save, sender=QuoteRequest)
def quote_created(sender, instance, created, **kwargs):
    if not created:
        return

    def run():
        try:
            import_quote(instance)
        except Exception:  # never break the contact form; the next CRM load retries
            logger.exception("Importing quote request %s into the CRM failed", instance.pk)

    transaction.on_commit(run)
