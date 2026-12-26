"""Accepting an order from the CRM, and what follows.

1. offer: the final price and the deadline go to the customer in an e-mail, with
   what they need to pay it. Paying is how they accept it.
2. paid: once the money is here. Confirms the contract, together with the terms.
"""

import logging

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from crm.roles import can
from crm.views import CrmSessionAuthentication

from . import emails
from .crm import COLLECTION
from .models import Order
from .notifications import update_deal
from .prices import forints
from .serializers import OfferSerializer

logger = logging.getLogger(__name__)


class MayEditOrders(IsAdminUser):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and can(request.user, COLLECTION, "upsert")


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


class OfferView(OrderActionView):
    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.paid_at or order.status in Order.FINISHED:
            return refused("Ezt a rendelést már kifizették vagy lezárták.")
        serializer = OfferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not settings.MERENGO_BANK_ACCOUNT:
            return refused("Hiányzik a számlaszám a szerver beállításaiból (MERENGO_BANK_ACCOUNT).", 503)
        data = serializer.validated_data
        order.final_price, order.work_days = data["price"], data["days"]
        try:
            sent = emails.send_offer(order, data["note"])
        except Exception:  # noqa: BLE001
            logger.exception("Could not send the offer for Merengő order %s", order.pk)
            sent = False
        if not sent:
            return refused("A levelet nem sikerült elküldeni, ezért semmi sem változott. Próbáld újra!", 502)
        order.status, order.offered_at = Order.Status.AWAITING, timezone.now()
        order.save()
        update_deal(
            order,
            f"Elfogadó levél elküldve ({order.number}): {forints(order.final_price)}, {emails.ready(order)}.",
        )
        return Response({"sent": True})


class PaidView(OrderActionView):
    def post(self, request, pk):
        """The payment is noted even if the letter about it fails; `sent` tells which."""
        with transaction.atomic():
            order = self.order(pk)
            if order.status not in (Order.Status.AWAITING, Order.Status.PAID):
                return refused("Ez a rendelés nem fizetésre vár.")
            order.status = Order.Status.PAID
            order.paid_at = order.paid_at or timezone.now()
            order.save()
        try:
            sent = emails.send_paid(order)
        except Exception:  # noqa: BLE001
            logger.exception("Could not confirm the payment of Merengő order %s", order.pk)
            sent = False
        update_deal(
            order,
            f"Kifizetve ({order.number}): {forints(order.final_price)}. "
            + ("A visszaigazolás elment." if sent else "A visszaigazolást NEM sikerült elküldeni."),
        )
        return Response({"sent": sent})
