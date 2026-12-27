"""The finished gift: what is in it, and the password that opens it.

For the CRM, once the order is paid for:
GET  /crm-api/merengo/orders/<id>/gift/       its content, at first put together from the order
POST /crm-api/merengo/orders/<id>/gift/       saves it
GET  /crm-api/merengo/orders/<id>/card/       its QR code card
POST /crm-api/merengo/orders/<id>/gift/files/ a signature to upload a 3D file made for it: {name, size}
POST /crm-api/merengo/orders/<id>/gift/files/<n>/   it is up; it takes the place of the old one of that name
DELETE  the same                              removes it
POST /crm-api/merengo/orders/<id>/password/   the password; {"renew": true} makes a new one
POST /crm-api/merengo/orders/<id>/deliver/    sends it all to the customer

For its page, merengo.eu/ajandek/<slug>:
POST /api/merengo/gifts/<slug>/unlock/        the content for {"password"}, or for the {"pass"} got with it
"""

import logging
import re
import secrets
from datetime import timedelta

from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response

from . import cards, emails, storage
from .crm import FileView
from .models import Gift, GiftFile, Order, OrderFile
from .notifications import update_deal
from .offers import OrderActionView, refused
from .serializers import MAX_NAMES, MAX_POLAROIDS, GiftSerializer
from .views import PublicView, Refused, remove

logger = logging.getLogger(__name__)

# A gift is made once it is paid for.
WITH_GIFT = (Order.Status.PAID, Order.Status.IN_PROGRESS, Order.Status.DELIVERED)
# The scenes that spell names (FlowerWagon.tsx, Fireside.tsx on merengo.eu)
WITH_NAMES = ("nevnap", "kandallo")
# As the scene built for the order calls them
MADE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MADE_FILES = 20
# The most that Cloudinary takes of such a file in our plan
MADE_BYTES = 10 * 1024 * 1024
SALT = "merengo-gift"
# How long a device that has opened it need not ask for the password again.
REMEMBERED = timedelta(days=30)


def gift_of(order):
    """Made when first asked for."""
    gift = Gift.objects.filter(order=order).first()
    if gift is None:
        gift = Gift(order=order)
        gift.renew()
    return gift


def first_content(order):
    """What the order says; the 3D places built after their stories are up to us."""
    memories = order.files.filter(kind=OrderFile.Kind.MEMORY)
    return {
        "scene": "" if order.scene == Order.Scene.CUSTOM else order.scene,
        "title": order.scene_title,
        "photos": [{"file": file.pk, "caption": file.note} for file in memories[:MAX_POLAROIDS]],
        "places": [{"title": place["title"], "place": ""} for place in order.places],
        "letter": order.letter,
        "names": [figure["name"][:20] for figure in order.figures[:MAX_NAMES]],
    }


def missing(content):
    """What it cannot be handed over without."""
    if not content:
        return "Előbb állítsd össze és mentsd el az ajándékot."
    if not content["scene"]:
        return "Válaszd ki a fő helyszínt."
    if not content["photos"]:
        return "Legalább egy kép kell bele."
    if content["scene"] in WITH_NAMES and not content["names"]:
        return "Ezen a helyszínen nevek is vannak: írj be legalább egyet."
    for place in content["places"]:
        if not place["place"]:
            return f"Válaszd ki, melyik 3D helyszín legyen ez: {place['title']}"
    return ""


def opened(gift):
    """The content as its page gets it."""
    order, content = gift.order, gift.content
    files = {file.pk: file for file in order.files.all()}

    def music(place, free):
        """Their own song for this place, or the royalty-free one they chose."""
        own = [file for file in files.values() if file.kind == OrderFile.Kind.AUDIO and file.place == place]
        return storage.view_link(own[0]) if own else f"/zene/{free}.mp3" if free else None

    return {
        "scene": content["scene"],
        "title": content["title"],
        "music": music(None, order.scene_music),
        "photos": [
            {"src": storage.view_link(files[photo["file"]]), "caption": photo["caption"]}
            for photo in content["photos"]
            if photo["file"] in files
        ],
        "places": [
            {**place, "music": music(i, order.places[i - 1].get("music"))}
            for i, place in enumerate(content["places"], 1)
        ],
        "letter": content["letter"],
        "names": content["names"],
        "files": {name: storage.made_link(file) for name, file in gift.models().items()},
    }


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
        response = Response({"gift": gift.slug, "password": gift.password})
        response["Cache-Control"] = "no-store"
        return response


class GiftView(OrderActionView):
    @transaction.atomic
    def get(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Ajándék csak kifizetett rendeléshez készül.")
        return self.answer(order, gift_of(order))

    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Ajándék csak kifizetett rendeléshez készül.")
        serializer = GiftSerializer(data=request.data, context={"order": order})
        serializer.is_valid(raise_exception=True)
        gift = gift_of(order)
        gift.content = serializer.validated_data
        gift.save(update_fields=["content"])
        return self.answer(order, gift)

    def answer(self, order, gift):
        return Response(
            {
                "url": gift.url,
                "content": gift.content or first_content(order),
                "saved": bool(gift.content),
                "missing": missing(gift.content),
                "sentAt": gift.sent_at,
                "files": [
                    {"id": file.pk, "name": name, "size": file.size} for name, file in gift.models().items()
                ],
            }
        )


class MadeFilesView(OrderActionView):
    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Ajándék csak kifizetett rendeléshez készül.")
        data = request.data if isinstance(request.data, dict) else {}
        name, size = data.get("name"), data.get("size")
        if not isinstance(name, str) or not MADE_NAME.fullmatch(name):
            return refused("A fájl nevében csak kisbetű (ékezet nélkül), szám és kötőjel lehet.", 400)
        if not isinstance(size, int) or not 0 < size <= MADE_BYTES:
            return refused("Egy 3D fájl legfeljebb 10 MB lehet.", 400)
        gift = gift_of(order)
        if name not in gift.models() and len(gift.models()) >= MADE_FILES:
            return refused(f"Egy ajándékhoz legfeljebb {MADE_FILES} 3D fájl tartozhat.")
        # Raw files keep their extension in their id.
        cloud_id = f"{storage.folder(order)}{secrets.token_hex(12)}.glb"
        file = GiftFile.objects.create(gift=gift, name=name, cloud_id=cloud_id)
        return Response({"id": file.pk, "upload": storage.sign_upload(file)}, status=201)


class MadeFileView(OrderActionView):
    def file(self, pk, number):
        return get_object_or_404(GiftFile, pk=number, gift__order=self.order(pk))

    @transaction.atomic
    def post(self, request, pk, number):
        file = self.file(pk, number)
        size = storage.arrived(file)
        if size is None:
            return refused("A fájl nem érkezett meg. Próbáld újra!")
        if size > MADE_BYTES:
            remove(file)
            return refused("Egy 3D fájl legfeljebb 10 MB lehet.", 400)
        for old in file.gift.made.filter(name=file.name).exclude(pk=file.pk):
            remove(old)
        file.size, file.ready = size, True
        file.save(update_fields=["size", "ready"])
        return Response({"id": file.pk, "name": file.name, "size": file.size})

    @transaction.atomic
    def delete(self, request, pk, number):
        remove(self.file(pk, number))
        return Response(status=204)


class CardView(FileView):
    def perform_content_negotiation(self, request, force=False):
        # Asked for by <img>, which does not accept JSON.
        return super().perform_content_negotiation(request, force=True)

    def get(self, request, pk):
        gift = get_object_or_404(Gift.objects.select_related("order"), order=pk)
        card = cards.png(cards.draw(gift.order.card, gift.url))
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
        problem = missing(gift.content)
        if problem:
            return refused(problem)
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
        if not gift.content or not gift.content["scene"]:
            raise Refused("not_ready", 409)
        # Changing the password voids it.
        remembered = signing.dumps([gift.slug, gift.changed_at.isoformat()], salt=SALT)
        response = Response({**opened(gift), "pass": remembered})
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
