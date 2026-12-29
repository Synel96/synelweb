"""The finished gift: the link of the work, the password that opens it, and the letter with both.

Each one is built by hand in the repository of merengo.eu; what is personal in it is published
encrypted there (scripts/gift.mjs), and its link, which carries the key, is given here.

For the CRM, once the order is paid for:
GET  /crm-api/merengo/orders/<id>/gift/       {link, url, sentAt}
POST /crm-api/merengo/orders/<id>/gift/       {link}: the finished work
GET  /crm-api/merengo/orders/<id>/card/       the chosen card with the QR code of its address
POST /crm-api/merengo/orders/<id>/password/   the password; {"renew": true} makes a new one
POST /crm-api/merengo/orders/<id>/deliver/    sends it all to the customer

For its page, merengo.eu/ajandek/<slug>:
POST /api/merengo/gifts/<slug>/unlock/        the key for {"password"}, or for the {"pass"} got with it
"""

import logging
import re
from datetime import timedelta

import requests
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response

from . import cards, emails
from .crm import FileView
from .models import Gift, Order
from .notifications import update_deal
from .offers import OrderActionView, refused
from .views import PublicView, Refused

logger = logging.getLogger(__name__)

# A gift is made once it is paid for.
WITH_GIFT = (Order.Status.PAID, Order.Status.IN_PROGRESS, Order.Status.DELIVERED)
# The address, short enough for the QR code on the cards, and the key: 32 bytes in base64
LINK = re.compile(r"(https://\S+)/(?:ajandek|en/gift|de/geschenk)/([a-z0-9][a-z0-9-]{0,15})/?#([A-Za-z0-9_-]{43})")
SALT = "merengo-gift"
# How long a device that has opened it need not ask for the password again.
REMEMBERED = timedelta(days=30)


def gift_of(order):
    """Made when first asked for."""
    gift = Gift.objects.select_related("order").filter(order=order).first()
    if gift is None:
        gift = Gift(order=order)
        gift.renew()
    return gift


def is_published(slug):
    """Whether its content is there on merengo.eu already."""
    url = f"{settings.MERENGO_SITE_URL}/ajandekok/{slug}/tartalom.bin"
    try:
        # Some hosts answer with a page instead of a 404.
        answer = requests.head(url, timeout=10)
    except requests.RequestException:
        logger.exception("Could not look for the Merengő gift %s", slug)
        return False
    return answer.status_code == 200 and "text/html" not in answer.headers.get("Content-Type", "")


class PasswordView(OrderActionView):
    """It never travels with the list of orders, only when somebody asks to see it."""

    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Jelszó csak kifizetett rendeléshez készül.")
        gift = gift_of(order)
        if request.data.get("renew") is True:
            gift.renew()
        response = Response({"password": gift.password})
        response["Cache-Control"] = "no-store"
        return response


class GiftView(OrderActionView):
    @transaction.atomic
    def get(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Ajándék csak kifizetett rendeléshez készül.")
        return self.answer(gift_of(order))

    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Ajándék csak kifizetett rendeléshez készül.")
        link = request.data.get("link") if isinstance(request.data, dict) else None
        match = LINK.fullmatch(link.strip()) if isinstance(link, str) and len(link) < 200 else None
        if match is None or match[1] != settings.MERENGO_SITE_URL:
            return refused("Ez nem egy kész emlék linkje. A teljes linket illeszd be, a # utáni résszel együtt.", 400)
        slug, key = match[2], match[3]
        if Gift.objects.filter(slug=slug).exclude(order=order).exists():
            return refused("Ez a link már egy másik rendeléshez tartozik.")
        if not is_published(slug):
            return refused("Ez az emlék még nincs kint a merengo.eu oldalon. Élesítsd, és próbáld újra!")
        gift = gift_of(order)
        gift.slug, gift.key = slug, key
        gift.save(update_fields=["slug", "key"])
        return self.answer(gift)

    def answer(self, gift):
        response = Response({"link": gift.link, "url": gift.url if gift.slug else "", "sentAt": gift.sent_at})
        response["Cache-Control"] = "no-store"
        return response


class CardView(FileView):
    def perform_content_negotiation(self, request, force=False):
        # Asked for by <img>, which does not accept JSON.
        return super().perform_content_negotiation(request, force=True)

    def get(self, request, pk):
        gift = get_object_or_404(Gift.objects.select_related("order").exclude(slug=None), order=pk)
        card = cards.png(cards.draw(gift.order.card, gift.url, gift.order.language))
        response = HttpResponse(card, content_type="image/png")
        response["Cache-Control"] = "private, no-store"
        return response


class DeliverView(OrderActionView):
    """The letter with the gift. The two years begin with the first one; it can be sent again."""

    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Csak kifizetett ajándékot lehet átadni.")
        note = request.data.get("note", "") if isinstance(request.data, dict) else None
        if not isinstance(note, str) or len(note) > 2_000:
            return refused("Az üzenet legfeljebb 2000 karakter lehet.", 400)
        gift = gift_of(order)
        if not gift.slug:
            return refused("Előbb add meg a kész emlék linkjét.")
        now = timezone.now()
        order.gift = gift
        order.status, order.finished_at = Order.Status.DELIVERED, order.finished_at or now
        try:
            sent = emails.send_gift(order, note.strip())
        except Exception:  # noqa: BLE001
            logger.exception("Could not hand over Merengő order %s", order.pk)
            sent = False
        if not sent:
            return refused("A levelet nem sikerült elküldeni, ezért semmi sem változott. Próbáld újra!", 502)
        order.save()
        gift.sent_at = now
        gift.save(update_fields=["sent_at"])
        update_deal(order, f"Átadva ({order.number}): a vevő megkapta az ajándék címét, jelszavát és a QR-kártyát.")
        return Response({"sent": True})


class UnlockView(PublicView):
    def post(self, request, slug):
        data = request.data if isinstance(request.data, dict) else {}
        if "pass" in data:
            gift = self.gift(slug)
            if not self.knows(gift, data["pass"]):
                raise Refused("ask_again")
        else:
            gift = self.unlock(slug, data.get("password"))
        # Changing the password voids it.
        remembered = signing.dumps([gift.slug, gift.changed_at.isoformat()], salt=SALT)
        response = Response({"key": gift.key, "pass": remembered})
        response["Cache-Control"] = "no-store"
        return response

    def gift(self, slug, gifts=Gift.objects):
        gift = gifts.filter(slug=slug, order__status__in=WITH_GIFT).first()
        if gift is None:
            raise Http404
        return gift

    def knows(self, gift, remembered):
        try:
            told = signing.loads(str(remembered), salt=SALT, max_age=REMEMBERED)
        except signing.BadSignature:
            return False
        return told == [gift.slug, gift.changed_at.isoformat()]

    def unlock(self, slug, typed):
        """Locked while checking, so that guesses sent together are all counted."""
        if not isinstance(typed, str) or len(typed) > 200:
            raise Refused("wrong_password")
        # The guess has to stay counted, so the refusal comes after the transaction.
        with transaction.atomic():
            gift = self.gift(slug, Gift.objects.select_for_update())
            result = gift.try_password(typed)
        if result == Gift.Result.LOCKED:
            logger.warning("Too many wrong passwords for Merengő gift %s", slug)
            wait = max(1, int((gift.locked_until() - timezone.now()).total_seconds()))
            raise Refused("too_many_tries", 429, retryAfter=wait)
        if result == Gift.Result.WRONG:
            raise Refused("wrong_password")
        return gift
