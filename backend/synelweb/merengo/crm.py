"""The orders in the CRM: its "Merengő" page lists them through crm.mappers, and
opens the customers' private files through the two views here."""

import logging
import re

import requests
from django.http import HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from crm.roles import can
from crm.views import CrmSessionAuthentication

from . import storage
from .models import Order, OrderFile

logger = logging.getLogger(__name__)

COLLECTION = "addon:merengo:orders"
RANGE = re.compile(r"^bytes=\d*-\d*$")
PASSED_ON = ("Content-Length", "Content-Range", "Accept-Ranges")


class MaySeeOrders(IsAdminUser):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and can(request.user, COLLECTION, "read")


class FileView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [MaySeeOrders]

    def file(self, pk):
        return get_object_or_404(OrderFile.objects.exclude(order__status=Order.Status.DRAFT), pk=pk)


class FileLinkView(FileView):
    """A link to the original file that works for ten minutes."""

    def post(self, request, pk):
        return Response({"url": storage.private_link(self.file(pk))})


class FilePreviewView(FileView):
    """The file itself, in a form that every browser can show or play."""

    def perform_content_negotiation(self, request, force=False):
        # Asked for by <img> and <audio>, which do not accept JSON.
        return super().perform_content_negotiation(request, force=True)

    def get(self, request, pk):
        file = self.file(pk)
        byte_range = request.headers.get("Range", "")
        try:
            source = storage.open_preview(file, byte_range if RANGE.match(byte_range) else None)
        except requests.RequestException:
            logger.exception("Could not open the Merengő file %s", file.pk)
            return HttpResponse(status=502)
        if source.status_code not in (200, 206):
            source.close()
            logger.error("Merengő file %s: Cloudinary answered %s", file.pk, source.status_code)
            return HttpResponse(status=502)
        response = StreamingHttpResponse(
            source.iter_content(64 * 1024),
            status=source.status_code,
            content_type="audio/mpeg" if file.kind == OrderFile.Kind.AUDIO else "image/jpeg",
        )
        response._resource_closers.append(source.close)
        for name in PASSED_ON:
            if name in source.headers:
                response[name] = source.headers[name]
        response["Cache-Control"] = "private, max-age=3600"
        return response
