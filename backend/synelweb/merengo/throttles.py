"""Limits on starting an order: anyone can do it, and it opens up storage."""

from rest_framework.throttling import SimpleRateThrottle


class OrderVisitorThrottle(SimpleRateThrottle):
    scope = "merengo_orders"

    def get_cache_key(self, request, view):
        # Fly sets this header itself; X-Forwarded-For can be made up.
        ident = request.headers.get("Fly-Client-IP") or self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class OrderGlobalThrottle(SimpleRateThrottle):
    """All visitors together: a daily ceiling on new uploads."""

    scope = "merengo_orders_global"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": "all"}
