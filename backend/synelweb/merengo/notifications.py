"""Tells about a new order: a deal in the CRM, a push notification, an e-mail.

The customers' stories and files stay out of all three; they only link to the
order in the CRM. Nothing here can fail the order itself.
"""

import logging
import threading

from collections import Counter

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from crm import push
from crm.handlers import iso
from crm.models import CrmLink, CrmRecord
from crm.quotes import _new_id, _record, _split_name

from . import emails
from .models import PLACES_INCLUDED, Order
from .prices import price_text

logger = logging.getLogger(__name__)

LINK_COLLECTION = "merengo-orders"
TAG = "Merengő"


def crm_path(order):
    return f"/merengo?id=mo-{order.pk}"


def crm_url(order):
    return (settings.CRM_ORIGINS or ["https://app.synelweb.hu"])[0].rstrip("/") + crm_path(order)


def _counted(count, included):
    extra = count - included
    return f"{count} (ebből {extra} felárral)" if extra > 0 else str(count)


def summary(order):
    figures = Counter(figure["kind"] for figure in order.figures)
    people, pets = (_counted(figures[kind], order.figures_included[kind]) for kind in ("person", "pet"))
    count = Counter(order.files.values_list("kind", flat=True))
    return "\n".join(
        [
            f"Rendelésszám: {order.number}",
            f"Alkalom: {order.get_occasion_display()}",
            f"Fő helyszín: {order.get_scene_display()}",
            f"Mikorra kell: {order.needed_by.isoformat() if order.needed_by else '-'}",
            f"Név: {order.name}",
            f"Nyelv: {order.get_language_display().lower()}",
            f"E-mail: {order.email}",
            f"Telefon: {order.phone or '-'}",
            f"További helyszínek: {_counted(len(order.places), PLACES_INCLUDED)}",
            f"Személyek: {people}",
            f"Kisállatok: {pets}",
            f"Fájlok: {count['memory']} emlékkép, {count['place']} kép a helyszínekről, "
            f"{count['model']} kép emberekről, állatokról, {count['audio']} saját zene",
            f"Jogdíjmentes zenék: {bool(order.scene_music) + sum(bool(p.get('music')) for p in order.places)}",
            f"Ár: {price_text(order.price) or '-'}",
            f"Fizetés: {order.get_payment_display() or '-'}",
            f"QR-kártya: {order.get_card_display() or '-'}",
            f"Referenciaként megmutatható: {'igen' if order.reference else 'nem'}",
            "",
            f"A feliratok, a történetek, a levél és a fájlok: {crm_url(order)}",
        ]
    )


@transaction.atomic
def add_to_crm(order):
    """A contact (or the one with the same e-mail address), a deal and an activity."""
    if CrmLink.objects.filter(collection=LINK_COLLECTION, object_id=order.pk).exists():
        return None
    at = iso(order.submitted_at)
    base = {"createdAt": at, "updatedAt": at, "custom": {}}
    contact = (
        CrmRecord.objects.filter(collection="contacts", data__email__iexact=order.email).order_by("id").first()
    )
    contact_id = contact.record_id if contact else _new_id()
    if contact is None:
        last, first = _split_name(order.name)
        _record(
            "contacts",
            contact_id,
            {
                **base,
                "firstName": first,
                "lastName": last,
                "email": order.email,
                "phone": order.phone,
                "jobTitle": "",
                "companyId": None,
                "tags": [TAG],
                "notes": "",
            },
        )
    deal_id = _new_id()
    service = f"{TAG} – {order.get_occasion_display()}"
    _record(
        "deals",
        deal_id,
        {
            **base,
            "title": f"{service} – {order.name}",
            "value": order.price.get("total", 0),
            "stageId": settings.CRM_QUOTE_STAGE,
            "contactId": contact_id,
            "companyId": None,
            "expectedCloseDate": None,
            "closedAt": None,
            "notes": "",
            "custom": {"service": service},
        },
    )
    _record(
        "activities",
        _new_id(),
        {
            **base,
            "kind": "email",
            "body": "Rendelés a merengo.eu oldalról\n\n" + summary(order),
            "at": at,
            "related": {"type": "deal", "id": deal_id},
        },
    )
    CrmLink.objects.create(
        collection=LINK_COLLECTION, record_id=deal_id, object_id=order.pk, extra={"contactId": contact_id}
    )
    return deal_id


def _update_deal(order, text):
    """The agreed price and what was written to the customer, on the deal of the order."""
    link = CrmLink.objects.filter(collection=LINK_COLLECTION, object_id=order.pk).first()
    deal = link and CrmRecord.objects.filter(collection="deals", record_id=link.record_id).first()
    if not deal:
        return
    at = iso(timezone.now())
    value = deal.data.get("value") if order.final_price is None else order.final_price
    deal.data = {**deal.data, "value": value, "updatedAt": at}
    deal.save()
    _record(
        "activities",
        _new_id(),
        {
            "createdAt": at,
            "updatedAt": at,
            "custom": {},
            "kind": "email",
            "body": text,
            "at": at,
            "related": {"type": "deal", "id": deal.record_id},
        },
    )


def update_deal(order, text):
    _quietly("CRM update", order, transaction.atomic(_update_deal), order, text)


def _send_push(order):
    payload = {
        "title": "Új Merengő-rendelés",
        "body": f"{order.name} · {order.get_occasion_display()}",
        "url": crm_path(order),
        "tag": f"merengo-{order.pk}",
    }
    push.send(payload, push.quote_subscriptions())


def _send_email(order):
    recipient = settings.QUOTE_NOTIFY_EMAIL
    if not recipient or not settings.EMAIL_HOST:
        return
    EmailMessage(
        subject=f"Új Merengő-rendelés: {order.name} ({order.get_occasion_display()})",
        body=summary(order),
        to=[recipient],
        reply_to=[order.email],
    ).send(fail_silently=False)


def _quietly(what, about, call, *args):
    try:
        return call(*args)
    except Exception:  # noqa: BLE001 - it is saved either way
        logger.exception("%s failed for Merengő %s %s", what, about._meta.model_name, about.pk)
        return None


def announce(order, *, run_async=True):
    deal_id = _quietly("CRM import", order, add_to_crm, order)

    def run():
        if deal_id:
            _quietly("Push notification", order, _send_push, order)
        _quietly("E-mail notification", order, _send_email, order)
        _quietly("Confirmation", order, emails.send_confirmation, order)

    if run_async:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()


# ---------- Withdrawals ----------


def _withdrawal_text(withdrawal):
    return "\n".join(
        [
            f"Név: {withdrawal.name}",
            f"E-mail: {withdrawal.email}",
            f"Melyik rendelés: {withdrawal.contract}",
            f"Nyelv: {withdrawal.get_language_display().lower()}",
            f"Beküldve: {emails.moment(withdrawal.created_at)}",
            f"Igazolás elküldve: {'igen' if withdrawal.receipt_sent_at else 'NEM, küldd el kézzel'}",
            f"Megjegyzés: {withdrawal.note or '-'}",
        ]
    )


def _withdrawal_to_crm(withdrawal):
    """An activity on the deal of the latest order sent in from the same address."""
    order = (
        Order.objects.filter(email__iexact=withdrawal.email)
        .exclude(submitted_at=None)
        .order_by("-submitted_at")
        .first()
    )
    link = order and CrmLink.objects.filter(collection=LINK_COLLECTION, object_id=order.pk).first()
    if not link:
        return
    at = iso(withdrawal.created_at)
    _record(
        "activities",
        _new_id(),
        {
            "createdAt": at,
            "updatedAt": at,
            "custom": {},
            "kind": "email",
            "body": "ELÁLLÁS a merengo.eu oldalról\n\n" + _withdrawal_text(withdrawal),
            "at": at,
            "related": {"type": "deal", "id": link.record_id},
        },
    )


def _withdrawal_push(withdrawal):
    payload = {
        "title": "Elállás a Merengőn",
        "body": f"{withdrawal.name} · {withdrawal.contract}",
        "url": "/merengo",
        "tag": f"merengo-withdrawal-{withdrawal.pk}",
    }
    push.send(payload, push.quote_subscriptions())


def _withdrawal_email(withdrawal):
    if settings.QUOTE_NOTIFY_EMAIL and settings.EMAIL_HOST:
        EmailMessage(
            subject=f"Merengő, elállás a szerződéstől: {withdrawal.name}",
            body=_withdrawal_text(withdrawal),
            to=[settings.QUOTE_NOTIFY_EMAIL],
            reply_to=[withdrawal.email],
        ).send(fail_silently=False)


def announce_withdrawal(withdrawal, *, run_async=True):
    """Returns whether the receipt has gone out: the page tells the customer."""
    receipt = bool(_quietly("Receipt", withdrawal, emails.send_receipt, withdrawal))

    def run():
        _quietly("CRM activity", withdrawal, _withdrawal_to_crm, withdrawal)
        _quietly("Push notification", withdrawal, _withdrawal_push, withdrawal)
        _quietly("E-mail notification", withdrawal, _withdrawal_email, withdrawal)

    if run_async:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()
    return receipt
