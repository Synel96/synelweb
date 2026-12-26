"""Orders from merengo.eu, without signing in.

1. POST orders/                      a draft: its id and its token
2. POST orders/<id>/files/           permission to upload one file to Cloudinary
   POST orders/<id>/files/<n>/remove/
3. POST orders/<id>/submit/          the form; the files are checked here

POST withdrawals/                    withdrawing from the contract

Everything after the first step needs the token. Errors carry a `code` for the
site to put into words.
"""

import logging
import secrets

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import APIView

from . import storage
from .models import Order, OrderFile
from .notifications import announce, announce_withdrawal
from .prices import price_of
from .serializers import FileRequestSerializer, SubmitSerializer, WithdrawalSerializer
from .throttles import OrderGlobalThrottle, OrderVisitorThrottle, WithdrawalThrottle

logger = logging.getLogger(__name__)


class Refused(APIException):
    def __init__(self, code, http=status.HTTP_400_BAD_REQUEST, **extra):
        super().__init__(code)
        self.status_code = http
        self.detail = {"code": code, **extra}


def max_bytes(kind):
    megabytes = settings.MERENGO_MAX_IMAGE_MB if kind in OrderFile.IMAGES else settings.MERENGO_MAX_AUDIO_MB
    return megabytes * 1024 * 1024


def max_files(kind):
    if kind == OrderFile.Kind.PLACE:
        return settings.MERENGO_MAX_PLACE_IMAGES
    if kind == OrderFile.Kind.MODEL:
        return settings.MERENGO_MAX_MODEL_IMAGES
    return settings.MERENGO_MAX_IMAGES if kind in OrderFile.IMAGES else settings.MERENGO_MAX_AUDIOS


class PublicView(APIView):
    # Public form: no session auth, so no CSRF check either.
    authentication_classes = []
    permission_classes = []

    def order(self, request, public_id):
        """The order, locked, if the request holds its token."""
        order = Order.objects.select_for_update().filter(public_id=public_id).first()
        token = request.data.get("token") if isinstance(request.data, dict) else None
        if order is None or not order.owned_by(token):
            raise Http404
        return order

    def draft(self, request, public_id):
        order = self.order(request, public_id)
        if order.status != Order.Status.DRAFT:
            raise Refused("already_sent", status.HTTP_409_CONFLICT)
        # Well before the cleanup takes the draft away, together with its files.
        if order.created_at < timezone.now() - timedelta(days=settings.MERENGO_DRAFT_DAYS):
            raise Refused("expired", status.HTTP_410_GONE)
        return order


class OrderStartView(PublicView):
    throttle_classes = [OrderVisitorThrottle, OrderGlobalThrottle]

    def post(self, request):
        if not storage.is_configured():
            raise Refused("unavailable", status.HTTP_503_SERVICE_UNAVAILABLE)
        order, token = Order.start()
        limits = {
            kind: {
                "files": max_files(kind),
                "bytes": max_bytes(kind),
                "formats": storage.FORMATS[kind].split(","),
            }
            for kind in OrderFile.Kind.values
        }
        return Response(
            {"id": str(order.public_id), "token": token, "limits": limits},
            status=status.HTTP_201_CREATED,
        )


class FileCreateView(PublicView):
    @transaction.atomic
    def post(self, request, public_id):
        order = self.draft(request, public_id)
        serializer = FileRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind = serializer.validated_data["kind"]
        if serializer.validated_data["size"] > max_bytes(kind):
            raise Refused("too_large")
        # Removed files free their place, but not without end.
        most = 3 * sum(max_files(kind) for kind in OrderFile.Kind.values)
        if order.files.filter(kind=kind).count() >= max_files(kind) or order.uploads_signed >= most:
            raise Refused("too_many")
        file = OrderFile.objects.create(
            order=order,
            kind=kind,
            name=serializer.validated_data["name"],
            cloud_id=storage.folder(order) + secrets.token_hex(12),
        )
        order.uploads_signed += 1
        order.save(update_fields=["uploads_signed"])
        return Response(
            {"id": file.pk, "upload": storage.sign_upload(file)}, status=status.HTTP_201_CREATED
        )


class FileRemoveView(PublicView):
    @transaction.atomic
    def post(self, request, public_id, pk):
        file = self.draft(request, public_id).files.filter(pk=pk).first()
        if file:
            remove(file)
        return Response({"status": "removed"})


def remove(file):
    try:
        storage.delete_file(file)
    except Exception:  # noqa: BLE001 - the cleanup deletes the whole folder later
        logger.exception("Could not delete the Merengő file %s", file.cloud_id)
    file.delete()


class OrderSubmitView(PublicView):
    def post(self, request, public_id):
        # Bad files are removed for good, so that must outlive the refusal:
        # it is raised only after the transaction.
        with transaction.atomic():
            refusal = self.submit(request, public_id)
        if refusal:
            raise refusal
        return Response({"status": "received"})

    def submit(self, request, public_id):
        if self.order(request, public_id).status != Order.Status.DRAFT:
            return None  # sent twice, e.g. the first answer got lost
        order = self.draft(request, public_id)
        # Honeypot filled in: a bot. The draft and its files expire by themselves.
        if str(request.data.get("company", "")).strip():
            return None

        serializer = SubmitSerializer(order, data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        sent = data.pop("files")
        prices = data.pop("prices", None)
        notes = {item["id"]: item["note"] for item in sent}
        belongs = {item["id"]: item for item in sent}

        # Only the customer can tell who and what is in the memories; the other
        # pictures belong to a place or a figure, which they describe.
        images = order.files.filter(kind=OrderFile.Kind.MEMORY, pk__in=notes)
        unnamed = [file.pk for file in images if not notes[file.pk].strip()]
        if unnamed:
            return Refused("notes_missing", files=unnamed)

        try:
            arrived = storage.uploaded(order)
        except Exception:  # noqa: BLE001
            logger.exception("Could not list the files of Merengő order %s", order.public_id)
            return Refused("unavailable", status.HTTP_503_SERVICE_UNAVAILABLE)

        kept, missing, too_large = [], [], []
        for file in order.files.all():
            found = arrived.get(file.cloud_id)
            if file.pk not in notes:
                remove(file)  # given up by the customer, e.g. a failed upload
            elif found is None:
                missing.append(file.pk)
            elif found["bytes"] > max_bytes(file.kind):
                too_large.append(file.pk)
                remove(file)
            else:
                file.note, file.format, file.size = notes[file.pk], found["format"], found["bytes"]
                if file.kind in (OrderFile.Kind.PLACE, OrderFile.Kind.AUDIO):
                    file.place = belongs[file.pk].get("place")
                elif file.kind == OrderFile.Kind.MODEL:
                    file.figure = belongs[file.pk].get("figure")
                kept.append(file)
        if missing:
            return Refused("files_missing", files=missing)
        if too_large:
            return Refused("too_large", files=too_large)
        if not any(file.kind == OrderFile.Kind.MEMORY for file in kept):
            return Refused("no_memories")
        # Every place and every figure is built from its pictures.
        for kind, name in ((OrderFile.Kind.PLACE, "place"), (OrderFile.Kind.MODEL, "figure")):
            count = len(serializer.validated_data.get(f"{name}s", []))
            shown = {getattr(file, name) for file in kept if file.kind == kind} - {None}
            if shown != set(range(1, count + 1)):
                return Refused(f"no_{name}_images")

        OrderFile.objects.bulk_update(kept, ["note", "place", "figure", "format", "size"])
        price = price_of(prices, data["scene"], data["places"], data.get("figures", [])) if prices else {}
        serializer.save(status=Order.Status.NEW, submitted_at=timezone.now(), price=price)
        transaction.on_commit(lambda: announce(order))
        return None


class WithdrawalView(PublicView):
    throttle_classes = [WithdrawalThrottle]

    def post(self, request):
        """Saved first; `receipt` tells whether the e-mail about it has gone out too."""
        if str(request.data.get("company", "")).strip():
            return Response({"at": timezone.now(), "receipt": True}, status=status.HTTP_201_CREATED)
        serializer = WithdrawalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        withdrawal = serializer.save()
        receipt = announce_withdrawal(withdrawal)
        return Response(
            {"at": withdrawal.created_at, "receipt": receipt}, status=status.HTTP_201_CREATED
        )
