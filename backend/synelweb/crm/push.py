"""Push notifications to the CRM users' devices (Web Push).

A user turns them on in the CRM (Beállítások → Értesítések) on each device
they want them on; from then on a new quote request is announced there,
also while the CRM is closed. The messages are signed with the server's
VAPID key pair, made and stored on first use, and encrypted for the device:
the push services (Google, Apple, Mozilla) cannot read them.

Never raises and never blocks the quote request on a push service.
"""

import base64
import json
import logging
import threading

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.db import transaction

from .models import PushKeys, PushSubscription

logger = logging.getLogger(__name__)

# A notification not delivered within a day (device off) is dropped.
TTL_SECONDS = 24 * 60 * 60
TIMEOUT_SECONDS = 10


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _new_keys():
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64url(public), _b64url(private)


def keys():
    """The VAPID key pair: (public, private), made on the first call."""
    row = PushKeys.objects.order_by("id").first()
    if row is None:
        with transaction.atomic():
            row = PushKeys.objects.select_for_update().order_by("id").first()
            if row is None:
                public, private = _new_keys()
                row = PushKeys.objects.create(public_key=public, private_key=private)
    return row.public_key, row.private_key


def public_key():
    return keys()[0]


def send(payload, subscriptions):
    """Send one notification to each subscription; returns how many went out.

    Subscriptions the push service no longer knows (the user turned
    notifications off in the browser, or it expired) are deleted.
    """
    from pywebpush import WebPushException, webpush

    private_key = keys()[1]
    data = json.dumps(payload, ensure_ascii=False)
    sent = 0
    for sub in list(subscriptions):
        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
                data=data,
                vapid_private_key=private_key,
                # A fresh dict each time: webpush adds the audience and expiry to it.
                vapid_claims={"sub": settings.CRM_PUSH_SUBJECT},
                ttl=TTL_SECONDS,
                timeout=TIMEOUT_SECONDS,
            )
            sent += 1
        except WebPushException as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410):
                sub.delete()
            else:
                logger.warning("Push to subscription %s failed: %s", sub.pk, status or exc)
        except Exception:  # noqa: BLE001 - one bad device must not stop the others
            logger.exception("Push to subscription %s failed", sub.pk)
    return sent


def staff_subscriptions():
    return PushSubscription.objects.filter(user__is_active=True, user__is_staff=True)


def quote_subscriptions():
    """Devices of the users who see the business area (quote requests are deals)."""
    from .roles import level

    subs = staff_subscriptions().select_related("user", "user__crm_profile")
    return [s for s in subs if level(s.user, "business") != "none"]


def quote_payload(quote, deal_id):
    service = quote.service_name or quote.service
    return {
        "title": "Új ajánlatkérés",
        "body": f"{quote.name} · {service}" if service else quote.name,
        "url": f"/deals?id={deal_id}",
        "tag": f"quote-{quote.pk}",
    }


def notify_new_quote(quote, deal_id, *, run_async=True):
    """Tell every subscribed CRM user about a new quote request."""

    def run():
        try:
            send(quote_payload(quote, deal_id), subscriptions)
        except Exception:  # noqa: BLE001
            logger.exception("Push notification for quote request %s failed", quote.pk)

    subscriptions = quote_subscriptions()
    if not subscriptions:
        return False
    if run_async:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()
    return True
