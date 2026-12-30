"""Accepting an order from the CRM, and what follows.

1. offer: the final price and the deadline go to the customer in an e-mail, with
   what they need to pay it. Paying is how they accept it.
2. paid: once the money is here. The work begins ("Készül"), and a letter says so; it
   confirms the contract, together with the terms.
   Paid by card, this happens by itself (see card.py).
3. invoice: made elsewhere; its PDF goes to the customer from here, or it is only noted
   that it has been sent.
4. extension: a delivered memory stays online for longer than its two years.

Or it is deleted, with everything the customer has sent; they are told in a letter.
"""

import logging

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from crm import audit
from crm.models import CrmLink
from crm.roles import can
from crm.views import CrmSessionAuthentication

from payments import checkout, sources

from . import card, cleanup, emails
from .crm import COLLECTION
from .models import Gift, Order
from .notifications import LINK_COLLECTION, update_deal
from .prices import forints
from .serializers import DeleteSerializer, ExtensionSerializer, OfferSerializer

logger = logging.getLogger(__name__)

INVOICE_SIZE = 5 * 1024 * 1024


class MayEditOrders(IsAdminUser):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and can(request.user, COLLECTION, "upsert")


class MayDeleteOrders(IsAdminUser):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and can(request.user, COLLECTION, "delete")


def refused(text, status=409):
    return Response({"detail": text}, status=status)


class OrderActionView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [MayEditOrders]

    def order(self, pk):
        """Locked, so that pressing twice does not send two letters."""
        order = Order.objects.select_for_update().exclude(status=Order.Status.DRAFT).filter(pk=pk).first()
        if order is None:
            raise Http404
        return order


def mark_paid(order, how):
    order.status, order.payment = Order.Status.IN_PROGRESS, how
    order.paid_at = order.paid_at or timezone.now()
    order.save()


def confirm_payment(order):
    """The letter about the payment; returns whether it has gone out."""
    try:
        sent = emails.send_paid(order)
    except Exception:  # noqa: BLE001
        logger.exception("Could not confirm the payment of Merengő order %s", order.pk)
        sent = False
    update_deal(
        order,
        f"Kifizetve, készül ({order.number}, {order.get_payment_display().lower()}): {forints(order.final_price)}. "
        + ("A visszaigazolás elment." if sent else "A visszaigazolást NEM sikerült elküldeni."),
    )
    return sent


class OfferView(OrderActionView):
    def post(self, request, pk):
        response, payment = self.offer(request, pk)
        if response.status_code == 200:
            # Only what this letter says can be paid from now on.
            checkout.cancel(card.payments_of(Order(pk=pk)).exclude(pk=payment and payment.pk))
        return response

    @transaction.atomic
    def offer(self, request, pk):
        order = self.order(pk)
        if order.paid_at or order.status in Order.FINISHED:
            return refused("Ezt a rendelést már kifizették vagy lezárták."), None
        serializer = OfferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not settings.MERENGO_BANK_ACCOUNT:
            return refused("Hiányzik a számlaszám a szerver beállításaiból (MERENGO_BANK_ACCOUNT).", 503), None
        data = serializer.validated_data
        order.final_price, order.work_days = data["price"], data["days"]
        payment = card.ask(order) if card.is_open() and data["price"] >= card.LEAST else None
        try:
            sent = emails.send_offer(order, data["note"], sources.link(payment) if payment else "")
        except Exception:  # noqa: BLE001
            logger.exception("Could not send the offer for Merengő order %s", order.pk)
            sent = False
        if not sent:
            if payment:
                payment.delete()
            return refused("A levelet nem sikerült elküldeni, ezért semmi sem változott. Próbáld újra!", 502), None
        order.status, order.offered_at = Order.Status.AWAITING, timezone.now()
        order.save()
        update_deal(
            order,
            f"Elfogadó levél elküldve ({order.number}): {forints(order.final_price)}, {emails.ready(order, 'hu')}.",
        )
        return Response({"sent": True}), payment


class PaidView(OrderActionView):
    def post(self, request, pk):
        """The payment is noted even if the letter about it fails; `sent` tells which."""
        with transaction.atomic():
            order = self.order(pk)
            again = order.paid_at and order.status in (Order.Status.PAID, Order.Status.IN_PROGRESS)
            if order.status != Order.Status.AWAITING and not again:
                return refused("Ez a rendelés nem fizetésre vár.")
            # Pressed again to resend the letter: it stays paid the way it was.
            how = order.payment if again else Order.Payment.TRANSFER
            mark_paid(order, how)
        checkout.cancel(card.payments_of(order))
        return Response({"sent": confirm_payment(order)})


class InvoiceView(OrderActionView):
    """The PDF is only passed on: it is kept where the invoice was made."""

    def post(self, request, pk):
        """Sends `file`; or `sent` tells whether the invoice has gone out in another way,
        and false takes back a mistaken press."""
        if "file" in request.FILES:
            return self.send(request.FILES["file"], pk)
        sent = request.data.get("sent") if isinstance(request.data, dict) else None
        if not isinstance(sent, bool):
            return refused("Hiányzik, hogy elment-e a számla.", 400)
        with transaction.atomic():
            order = self.order(pk)
            if not order.paid_at:
                return refused("Ezt a rendelést még nem fizették ki.")
            if sent == bool(order.invoiced_at):
                return Response({"sent": sent})
            order.invoiced_at = timezone.now() if sent else None
            order.save(update_fields=["invoiced_at"])
        update_deal(order, f"Számla elküldve ({order.number})." if sent else f"A számla mégsem ment el ({order.number}).")
        return Response({"sent": sent})

    @transaction.atomic
    def send(self, file, pk):
        order = self.order(pk)
        if not order.paid_at:
            return refused("Ezt a rendelést még nem fizették ki.")
        if file.size > INVOICE_SIZE:
            return refused("A számla legfeljebb 5 MB lehet.", 400)
        pdf = file.read()
        if not pdf.startswith(b"%PDF-"):
            return refused("Ez nem PDF. A számlát PDF-ben töltsd fel!", 400)
        try:
            sent = emails.send_invoice(order, pdf)
        except Exception:  # noqa: BLE001
            logger.exception("Could not send the invoice of Merengő order %s", order.pk)
            sent = False
        if not sent:
            return refused("A számlát nem sikerült elküldeni, ezért semmi sem változott. Próbáld újra!", 502)
        order.invoiced_at = timezone.now()
        order.save(update_fields=["invoiced_at"])
        update_deal(order, f"A számla levélben elment a vevőnek ({order.number}).")
        return Response({"sent": True})


class ExtensionView(OrderActionView):
    def post(self, request, pk):
        """It is extended even if the letter about it fails; `sent` tells which."""
        serializer = ExtensionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            order = self.order(pk)
            if order.online_until() is None:
                return refused("Csak átadott emléket lehet meghosszabbítani.")
            if abs(order.online_until() - data["until"]).total_seconds() >= 1:
                return refused("Közben megváltozott a lejárat. Frissítsd az oldalt, és nézd meg az új dátumot!")
            order.extend(data["years"])
            order.save(update_fields=["extended_until", "expiry_warned_at"])
        try:
            sent = emails.send_extension(order, data["note"])
        except Exception:  # noqa: BLE001
            logger.exception("Could not write about the extension of Merengő order %s", order.pk)
            sent = False
        until = emails.day(order.online_until().astimezone(emails.BUDAPEST))
        update_deal(
            order,
            f"Meghosszabbítva ({order.number}): {data['years']} év, {forints(data['price'])}. Új lejárat: {until} "
            + ("A levél elment." if sent else "A levelet NEM sikerült elküldeni."),
        )
        return Response({"sent": sent})


class DeleteView(OrderActionView):
    permission_classes = [MayDeleteOrders]

    def post(self, request, pk):
        """Deleted only once the letter has gone out, unless `letter` is false.

        One handed over needs `delivered` too, and gets no letter: that says it will not be made."""
        serializer = DeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            order = self.order(pk)
            if order.status == Order.Status.DELIVERED:
                if not data["delivered"]:
                    return refused("Ez az emlék már a vevőnél van. A törléssel nála sem nyílik meg többé.")
                data["letter"] = False
            if data["letter"] and not self.tell(order, data["note"]):
                return refused("A levelet nem sikerült elküldeni, ezért a rendelés megmaradt.", 502)
            record_id = f"mo-{order.pk}"
            audit.record_change(
                request.user, COLLECTION, record_id, "delete", {"name": f"{order.number} {order.name}"}, None
            )
            update_deal(
                order,
                f"Rendelés törölve ({order.number}). "
                + ("A vevőnek elment a levél." if data["letter"] else "A vevő nem kapott levelet."),
            )
            CrmLink.objects.filter(collection__in=(COLLECTION, LINK_COLLECTION), object_id=order.pk).delete()
            Gift.objects.filter(order=order).delete()
            cleanup.discard(order)
        checkout.cancel(card.payments_of(order))
        cleanup.wipe(order)
        return Response({"sent": data["letter"]})

    def tell(self, order, note):
        try:
            return emails.send_deleted(order, note)
        except Exception:  # noqa: BLE001
            logger.exception("Could not write about the deletion of Merengő order %s", order.pk)
            return False
