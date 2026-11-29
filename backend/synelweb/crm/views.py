"""The CRM API (/crm-api/): sign-in with the Django users, load and sync.

Only active staff users may use it – the same people who could use the
admin. The session cookie and the CSRF check are Django's own; the CSRF
token is also returned in the JSON body, because the CRM runs on another
subdomain and cannot read the API's cookies.
"""

import logging
import re
import time

from cloudinary.utils import api_sign_request
from django.conf import settings

from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.authentication import CSRFCheck, SessionAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.deploy_hooks import trigger_vercel_deploy

from .handlers import GenericHandler, RecordError
from .mappers import MAPPED
from .quotes import import_pending_quotes

logger = logging.getLogger(__name__)

COLLECTION_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*(:[a-z0-9_-]+){0,2}$")
ID_PATTERN = re.compile(r"^[A-Za-z0-9@._:-]{1,100}$")
MAX_CHANGES = 500
CORE_COLLECTIONS = ("contacts", "companies", "deals", "tasks", "activities")


def handler_for(collection):
    mapped = MAPPED.get(collection)
    return mapped(collection) if mapped else GenericHandler(collection)


def session_payload(request):
    user = request.user
    payload = {"authenticated": False, "csrfToken": get_token(request)}
    if user.is_authenticated and user.is_active and user.is_staff:
        payload["authenticated"] = True
        payload["user"] = {"username": user.get_username(), "name": user.get_full_name()}
    return payload


class CrmSessionAuthentication(SessionAuthentication):
    """Session auth that answers 401 (not 403) when signed out."""

    def authenticate_header(self, request):
        return "Session"


def enforce_csrf(request):
    """CSRF check for the sign-in/out views, which run signed out as well.

    DRF only checks CSRF for signed-in users; without this a third-party
    page could sign the visitor in to an account of its own.
    """
    check = CSRFCheck(lambda req: None)
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise PermissionDenied(f"CSRF: {reason}")


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SessionView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(session_payload(request))


@method_decorator(ensure_csrf_cookie, name="dispatch")
class LoginView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "crm_login"

    def post(self, request):
        enforce_csrf(request)
        username = request.data.get("username")
        password = request.data.get("password")
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
            return Response({"detail": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active or not user.is_staff:
            return Response({"detail": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        login(request, user)
        return Response(session_payload(request))


class LogoutView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [AllowAny]

    def post(self, request):
        enforce_csrf(request)
        logout(request)
        return Response(session_payload(request))


class DataView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        try:
            import_pending_quotes()
        except Exception:
            logger.exception("Importing quote requests into the CRM failed")
        names = set(CORE_COLLECTIONS) | set(MAPPED)
        from .models import CrmRecord

        names |= set(CrmRecord.objects.values_list("collection", flat=True).distinct())
        collections = {}
        errors = []
        for name in sorted(names):
            # One broken table (e.g. a missing migration) must not keep the
            # CRM from loading; that collection is left out and reported.
            try:
                with transaction.atomic():
                    collections[name] = handler_for(name).load()
            except Exception:
                logger.exception("Loading CRM collection %s failed", name)
                errors.append(name)
        return Response({"collections": collections, "errors": errors})


class SyncView(APIView):
    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request):
        changes = request.data.get("changes") if isinstance(request.data, dict) else None
        if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
            return Response({"detail": "changes: lista kell"}, status=status.HTTP_400_BAD_REQUEST)

        results = []
        deploy = False
        for change in changes:
            collection = change.get("collection") if isinstance(change, dict) else None
            record_id = change.get("id") if isinstance(change, dict) else None
            op = change.get("op") if isinstance(change, dict) else None
            result = {"collection": collection, "id": record_id, "ok": False}
            if not (
                isinstance(collection, str)
                and COLLECTION_PATTERN.match(collection)
                and isinstance(record_id, str)
                and ID_PATTERN.match(record_id)
                and op in ("upsert", "delete")
            ):
                result["error"] = "Érvénytelen módosítás"
                results.append(result)
                continue
            handler = handler_for(collection)
            try:
                with transaction.atomic():
                    if op == "delete":
                        handler.delete(record_id)
                    else:
                        record = change.get("record")
                        if not isinstance(record, dict) or record.get("id") != record_id:
                            raise RecordError("Érvénytelen rekord")
                        handler.upsert(record_id, record)
                result["ok"] = True
                deploy = deploy or getattr(handler, "needs_deploy", False)
            except RecordError as exc:
                result["error"] = f"{record_title(change)}: {exc}"
            except Exception:
                logger.exception("CRM sync failed for %s/%s", collection, record_id)
                result["error"] = f"{record_title(change)}: szerverhiba"
            results.append(result)
        if deploy:
            transaction.on_commit(lambda: trigger_vercel_deploy("crm content changed"))
        return Response({"results": results})


def record_title(change):
    record = change.get("record") if isinstance(change, dict) else None
    if isinstance(record, dict):
        for key in ("title", "name", "lastName"):
            if isinstance(record.get(key), str) and record[key].strip():
                return record[key].strip()[:60]
    return change.get("id") if isinstance(change, dict) else "?"


# Image formats the CRM may upload; part of the signature, so Cloudinary
# refuses anything else.
UPLOAD_FORMATS = "jpg,jpeg,png,webp,avif,heic,gif"
FOLDER_PATTERN = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$")


class UploadSignatureView(APIView):
    """A signed Cloudinary upload for a signed-in CRM user.

    The browser uploads straight to Cloudinary (no file passes through the
    API), but only with this signature: the API secret stays on the server,
    and the signature only covers the CRM's media folder and image formats.
    It is valid for an hour (Cloudinary checks the timestamp).
    """

    authentication_classes = [CrmSessionAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request):
        storage = getattr(settings, "CLOUDINARY_STORAGE", {}) or {}
        cloud_name, api_key, api_secret = (storage.get(k) for k in ("CLOUD_NAME", "API_KEY", "API_SECRET"))
        if not (cloud_name and api_key and api_secret):
            return Response({"detail": "A Cloudinary nincs beállítva."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        root = settings.CRM_MEDIA_FOLDER.strip("/")
        folder = request.data.get("folder") if isinstance(request.data, dict) else None
        folder = folder.strip("/") if isinstance(folder, str) else ""
        if not folder or len(folder) > 200 or not FOLDER_PATTERN.match(folder):
            folder = root
        elif folder != root and not folder.startswith(f"{root}/"):
            folder = f"{root}/{folder}"

        params = {"folder": folder, "allowed_formats": UPLOAD_FORMATS, "timestamp": int(time.time())}
        return Response(
            {
                "cloudName": cloud_name,
                "apiKey": api_key,
                "signature": api_sign_request(params, api_secret),
                "params": {key: str(value) for key, value in params.items()},
            }
        )
