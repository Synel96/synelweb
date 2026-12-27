"""Paying by card, without signing in.

GET  <id>/           what it is for, and whether it can still be paid
POST <id>/checkout/  the address of Stripe's payment page
POST webhook/        Stripe tells here that something was paid
"""

import json
import logging

import stripe
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from . import checkout
from .models import Payment

logger = logging.getLogger(__name__)

PAID_EVENTS = ("checkout.session.completed", "checkout.session.async_payment_succeeded")


class CheckoutThrottle(SimpleRateThrottle):
    scope = "payment_checkout"

    def get_cache_key(self, request, view):
        # Fly sets this header itself; X-Forwarded-For can be made up.
        ident = request.headers.get("Fly-Client-IP") or self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class PublicView(APIView):
    authentication_classes = []
    permission_classes = []


class PaymentView(PublicView):
    def get(self, request, public_id):
        payment = get_object_or_404(Payment, public_id=public_id)
        if payment.status == Payment.Status.PAID:
            state = "paid"
        else:
            state = "open" if checkout.payable(payment) else "closed"
        # Nothing about the customer: the link may be passed on.
        response = Response(
            {
                "title": payment.title,
                "description": payment.description,
                "amount": payment.amount,
                "expiresAt": payment.expires_at,
                "state": state,
                "test": settings.STRIPE_SECRET_KEY.startswith(("sk_test_", "rk_test_")),
            }
        )
        response["Cache-Control"] = "no-store"
        return response


class CheckoutView(PublicView):
    throttle_classes = [CheckoutThrottle]

    def post(self, request, public_id):
        payment = get_object_or_404(Payment, public_id=public_id)
        try:
            return Response({"url": checkout.open_page(payment)})
        except checkout.NotPayable:
            return Response({"code": "not_payable"}, status=409)
        except checkout.Unavailable:
            return Response({"code": "unavailable"}, status=503)
        except stripe.StripeError:
            logger.exception("Could not open the Stripe page of payment %s", payment.pk)
            return Response({"code": "unavailable"}, status=503)


@csrf_exempt
@require_POST
def webhook(request):
    """Only Stripe can sign its messages. An error here makes it try again for days."""
    if not checkout.is_configured():
        return HttpResponse(status=503)
    try:
        stripe.WebhookSignature.verify_header(
            request.body.decode(),
            request.headers.get("Stripe-Signature", ""),
            settings.STRIPE_WEBHOOK_SECRET,
            tolerance=stripe.Webhook.DEFAULT_TOLERANCE,
        )
        event = json.loads(request.body)
    except (stripe.SignatureVerificationError, ValueError):
        return HttpResponse(status=400)
    if event.get("type") in PAID_EVENTS:
        session = event["data"]["object"]
        if session.get("payment_status") == "paid":
            checkout.note_paid(session, live=bool(event.get("livemode")))
    return HttpResponse(status=200)
