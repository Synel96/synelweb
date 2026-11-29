"""Quote requests from the site's contact page as CRM contacts and deals.

Each new request becomes (once) a contact – or reuses the contact with the
same e-mail address –, a deal in the first pipeline stage and an e-mail
activity with the message, in the CRM's own collections (CrmRecord).
"""

import secrets

from django.conf import settings
from django.db import transaction

from quotes.models import QuoteRequest
from quotes.notifications import _body

from .handlers import iso
from .models import CrmLink, CrmRecord

LINK_COLLECTION = "quote-requests"


def _split_name(name):
    """'Kovács Péter' → ('Kovács', 'Péter'): Hungarian order, family name first."""
    parts = (name or "").split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _new_id():
    return secrets.token_hex(8)


def _record(collection, record_id, data):
    CrmRecord.objects.create(collection=collection, record_id=record_id, data={"id": record_id, **data})


def import_quote(quote):
    """Create the CRM records for one quote request (no-op if already done)."""
    with transaction.atomic():
        if CrmLink.objects.filter(collection=LINK_COLLECTION, object_id=quote.pk).exists():
            return None
        at = iso(quote.created_at)
        base = {"createdAt": at, "updatedAt": at, "custom": {}}

        contact = None
        if quote.email:
            contact = (
                CrmRecord.objects.filter(collection="contacts", data__email__iexact=quote.email)
                .order_by("id")
                .first()
            )
        if contact is not None:
            contact_id = contact.record_id
        else:
            contact_id = _new_id()
            last, first = _split_name(quote.name)
            _record(
                "contacts",
                contact_id,
                {
                    **base,
                    "firstName": first,
                    "lastName": last,
                    "email": quote.email,
                    "phone": quote.phone,
                    "jobTitle": "",
                    "companyId": None,
                    "tags": [settings.CRM_QUOTE_TAG] if settings.CRM_QUOTE_TAG else [],
                    "notes": "",
                },
            )

        deal_id = _new_id()
        service = quote.service_name or quote.service
        _record(
            "deals",
            deal_id,
            {
                **base,
                "title": f"{service} – {quote.name}" if service else quote.name,
                "value": 0,
                "stageId": settings.CRM_QUOTE_STAGE,
                "contactId": contact_id,
                "companyId": None,
                "expectedCloseDate": None,
                "closedAt": None,
                "notes": "",
                "custom": {
                    "service": service,
                    "budget": quote.get_budget_display() or quote.get_ad_budget_display() or None,
                    "timeline": quote.get_timeline_display() or None,
                    "quoteRequest": quote.pk,
                },
            },
        )
        _record(
            "activities",
            _new_id(),
            {
                **base,
                "kind": "email",
                "body": "Ajánlatkérés a weboldalról\n\n" + _body(quote),
                "at": at,
                "related": {"type": "deal", "id": deal_id},
            },
        )
        CrmLink.objects.create(
            collection=LINK_COLLECTION,
            record_id=deal_id,
            object_id=quote.pk,
            extra={"contactId": contact_id},
        )
        return deal_id


def import_pending_quotes():
    """Import every request not imported yet (e.g. the ones before the CRM)."""
    done = CrmLink.objects.filter(collection=LINK_COLLECTION).values_list("object_id", flat=True)
    for quote in QuoteRequest.objects.exclude(pk__in=list(done)).order_by("created_at"):
        import_quote(quote)
