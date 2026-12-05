"""Limits on Syna: every question is a Gemini call (cost, free-tier quota)."""

from rest_framework.throttling import SimpleRateThrottle


class _PerVisitorThrottle(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class AssistantBurstThrottle(_PerVisitorThrottle):
    scope = "assistant_burst"


class AssistantDailyThrottle(_PerVisitorThrottle):
    scope = "assistant_daily"


class AssistantGlobalThrottle(SimpleRateThrottle):
    """All visitors together: a daily ceiling on Gemini calls."""

    scope = "assistant_global"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": "all"}
