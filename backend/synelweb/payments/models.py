import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone


class Payment(models.Model):
    """Something to be paid by card, through Stripe's own payment page.

    Whoever knows its public_id (it is in the link they get) can see what it is
    for and pay it. What it belongs to, and what happens once it is paid, is up to
    its source (see sources.py). Card details never reach this server.
    """

    class Source(models.TextChoices):
        SYNELWEB = "synelweb", "Synelweb"
        MERENGO = "merengo", "Merengő"

    class Status(models.TextChoices):
        OPEN = "open", "Fizetésre vár"
        PAID = "paid", "Kifizetve"
        CANCELLED = "cancelled", "Visszavonva"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    source = models.CharField(
        "Honnan", max_length=12, choices=Source.choices, default=Source.SYNELWEB, editable=False
    )
    # The row of the source it is for, e.g. the Merengő order.
    source_id = models.BigIntegerField(null=True, blank=True, editable=False)

    title = models.CharField("Mit fizet", max_length=120, help_text="Az ügyfél ezt látja a fizetésnél.")
    description = models.CharField("Leírás", max_length=300, blank=True)
    amount = models.PositiveIntegerField("Összeg (Ft)")
    customer_name = models.CharField("Ügyfél neve", max_length=120, blank=True)
    customer_email = models.EmailField("Ügyfél e-mail-címe", blank=True)

    status = models.CharField(
        "Állapot", max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True, editable=False
    )
    expires_at = models.DateTimeField("Eddig fizethető", null=True, blank=True)
    created_at = models.DateTimeField("Létrehozva", auto_now_add=True)
    paid_at = models.DateTimeField("Kifizetve", null=True, blank=True, editable=False)

    # The payment page opened last; there is never more than one that can be paid.
    session_id = models.CharField(max_length=200, blank=True, editable=False)
    # What to look for in the Stripe dashboard, e.g. to refund it.
    intent_id = models.CharField("Stripe-azonosító", max_length=200, blank=True, editable=False)
    live = models.BooleanField("Éles (nem teszt)", default=False, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Fizetés"
        verbose_name_plural = "Fizetések"
        constraints = [
            # Stripe takes no less than 175 Ft.
            models.CheckConstraint(condition=Q(amount__gte=175), name="payment_amount_at_least_175"),
        ]

    def __str__(self):
        return f"{self.title} – {self.amount} Ft"

    @property
    def expired(self):
        return self.expires_at is not None and self.expires_at <= timezone.now()
