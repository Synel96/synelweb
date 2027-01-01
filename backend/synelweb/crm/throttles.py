"""The limit on guessing passwords. The same people can sign in at the CRM and at
Django's admin, so the two count together: otherwise one would get round the other."""

from django.http import HttpResponse
from rest_framework.throttling import SimpleRateThrottle


class LoginThrottle(SimpleRateThrottle):
    scope = "crm_login"

    def get_cache_key(self, request, view):
        # Fly sets this header itself; X-Forwarded-For can be made up.
        ident = request.headers.get("Fly-Client-IP") or self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


def limited_login(login):
    """The admin's own sign-in page, with the limit."""

    def view(request, *args, **kwargs):
        if request.method == "POST":
            throttle = LoginThrottle()
            if not throttle.allow_request(request, None):
                response = HttpResponse(
                    "Túl sok próbálkozás. Próbáld újra később!",
                    status=429,
                    content_type="text/plain; charset=utf-8",
                )
                response["Retry-After"] = str(int(throttle.wait() or 3600))
                return response
        return login(request, *args, **kwargs)

    return view
