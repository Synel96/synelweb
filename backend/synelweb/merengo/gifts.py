"""The password of a finished gift.

POST /crm-api/merengo/orders/<id>/password/   the CRM asks for it; {"renew": true} makes a new one
POST /api/merengo/gifts/<gift id>/unlock/     the page of the gift asks if a typed one is right
"""

import logging

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.response import Response

from .models import Gift, Order
from .offers import OrderActionView, refused
from .views import PublicView, Refused

logger = logging.getLogger(__name__)

# A gift is made once it is paid for.
WITH_GIFT = (Order.Status.PAID, Order.Status.IN_PROGRESS, Order.Status.DELIVERED)


class PasswordView(OrderActionView):
    """It never travels with the list of orders, only when somebody asks to see it."""

    @transaction.atomic
    def post(self, request, pk):
        order = self.order(pk)
        if order.status not in WITH_GIFT:
            return refused("Jelszó csak kifizetett rendeléshez készül.")
        gift = Gift.objects.filter(order=order).first() or Gift(order=order)
        if gift.pk is None or request.data.get("renew") is True:
            gift.renew()
        response = Response({"gift": str(gift.public_id), "password": gift.password})
        response["Cache-Control"] = "no-store"
        return response


class UnlockView(PublicView):
    def post(self, request, public_id):
        """Locked while checking, so that guesses sent together are all counted."""
        typed = request.data.get("password") if isinstance(request.data, dict) else None
        if not isinstance(typed, str) or len(typed) > 200:
            raise Refused("wrong_password")
        # The guess has to stay counted, so the refusal comes after the transaction.
        with transaction.atomic():
            gift = Gift.objects.select_for_update().filter(public_id=public_id).first()
            if gift is None:
                raise Http404
            result = gift.try_password(typed)
        if result == Gift.Result.LOCKED:
            logger.warning("Too many wrong passwords for Merengő gift %s", public_id)
            wait = max(1, int((gift.locked_until() - timezone.now()).total_seconds()))
            raise Refused("too_many_tries", 429, retryAfter=wait)
        if result == Gift.Result.WRONG:
            raise Refused("wrong_password")
        # Changes with the password: the page can ask again on a device that remembers an older one.
        return Response({"status": "open", "since": gift.changed_at})
