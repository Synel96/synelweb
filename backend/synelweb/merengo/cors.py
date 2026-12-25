"""merengo.eu may call the order endpoints, and nothing else on this server.

It is deliberately not in CORS_ALLOWED_ORIGINS: that list is also trusted by
the CRM API.
"""

from corsheaders.signals import check_request_enabled
from django.conf import settings
from django.dispatch import receiver

PATH = "/api/merengo/"


@receiver(check_request_enabled, dispatch_uid="merengo-cors")
def allow_merengo(sender, request, **kwargs):
    return request.path.startswith(PATH) and request.headers.get("Origin") in settings.MERENGO_ORIGINS
