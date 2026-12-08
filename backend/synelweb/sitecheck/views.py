import hashlib
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .ai_summary import summarise
from .compare import compare, scorecard
from .models import SiteCheck
from .pagespeed import PageSpeedError, run_pagespeed
from .seo_audit import run_seo_audit
from .serializers import SiteCheckCompareSerializer, SiteCheckRequestSerializer
from .throttles import (
    SiteCheckBurstThrottle,
    SiteCheckDailyThrottle,
    SiteCheckExplainGlobalThrottle,
    SiteCheckExplainThrottle,
    SiteCheckGlobalThrottle,
    SiteCheckHourlyThrottle,
)

logger = logging.getLogger(__name__)

CACHE_SECONDS = 30 * 60
# A failed summary is not retried for a while: a quota error or an outage
# would otherwise be hit again by every visitor of the same result.
EXPLAIN_FAILURE_SECONDS = 5 * 60
# Longer than a Gemini call may take (2 × 25 s), so a stuck lock frees itself.
EXPLAIN_LOCK_SECONDS = 90
ERROR_STATUS = {
    "unreachable": status.HTTP_422_UNPROCESSABLE_ENTITY,
    "quota": status.HTTP_503_SERVICE_UNAVAILABLE,
    "upstream": status.HTTP_502_BAD_GATEWAY,
    "busy": status.HTTP_503_SERVICE_UNAVAILABLE,
}

# A check holds a server thread for up to a minute while Lighthouse runs.
# The app serves every API from one process (gunicorn --threads 8), so only a
# few checks may run at once; the rest are told to try again in a moment
# instead of queueing up and starving the other endpoints.
MAX_CONCURRENT_CHECKS = 3
_running_checks = threading.BoundedSemaphore(MAX_CONCURRENT_CHECKS)


def check_digest(url, strategy, lang):
    """The cache identity of one check (the result and its summary share it)."""
    return hashlib.sha256(f"{url}|{strategy}|{lang}".encode()).hexdigest()


def _safe_seo_audit(url):
    try:
        return run_seo_audit(url)
    except Exception:  # noqa: BLE001 - an extra must never break the check
        logger.exception("SEO audit failed for %s", url)
        return None


class SiteCheckAPIView(APIView):
    """Runs a Lighthouse check of a public website through PageSpeed Insights."""

    throttle_classes = [
        SiteCheckBurstThrottle,
        SiteCheckHourlyThrottle,
        SiteCheckDailyThrottle,
        SiteCheckGlobalThrottle,
    ]
    # Public tool: no session auth, so no CSRF check.
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        serializer = SiteCheckRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        url = serializer.validated_data["url"]
        strategy = serializer.validated_data["strategy"]
        lang = serializer.validated_data["lang"]

        cache_key = f"sitecheck:{check_digest(url, strategy, lang)}"
        result = cache.get(cache_key)
        if result is None:
            if not _running_checks.acquire(blocking=False):
                return Response({"error": "busy"}, status=ERROR_STATUS["busy"])
            try:
                result = self._run(url, strategy, lang)
            finally:
                _running_checks.release()
            if isinstance(result, Response):
                return result
            cache.set(cache_key, result, CACHE_SECONDS)
            scores = result["scores"]
            SiteCheck.objects.create(
                url=url,
                strategy=strategy,
                site_language=lang,
                performance=scores["performance"],
                accessibility=scores["accessibility"],
                best_practices=scores["bestPractices"],
                seo=scores["seo"],
            )

        return Response({"url": url, "strategy": strategy, **result})

    @staticmethod
    def _run(url, strategy, lang):
        """Lighthouse and the SEO basics, or an error Response."""
        # The SEO basics read the page's HTML directly, alongside the (much
        # slower) Lighthouse run; they never fail the check.
        with ThreadPoolExecutor(max_workers=1) as pool:
            seo_future = pool.submit(_safe_seo_audit, url)
            try:
                result = run_pagespeed(url, strategy, lang)
            except PageSpeedError as error:
                return Response({"error": error.code}, status=ERROR_STATUS[error.code])
            return {**result, "seo": seo_future.result()}


class SiteCheckExplainAPIView(APIView):
    """A plain-language summary of a check that has just run (Google Gemini).

    The site asks for it right after showing the measured results. It reads
    the result from the check's cache, so it never runs a check itself; a
    result that is no longer cached answers 404 {"error": "expired"}. One
    Gemini call per result at a time: whoever asks meanwhile gets 202 and
    asks again shortly. Anything else that goes wrong (feature off, Gemini
    failing) answers 200 {"summary": null}: no summary, never an error page.
    """

    throttle_classes = [SiteCheckExplainThrottle, SiteCheckExplainGlobalThrottle]
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        serializer = SiteCheckRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        url = serializer.validated_data["url"]
        strategy = serializer.validated_data["strategy"]
        lang = serializer.validated_data["lang"]

        digest = check_digest(url, strategy, lang)
        result = cache.get(f"sitecheck:{digest}")
        if result is None:
            return Response({"error": "expired"}, status=status.HTTP_404_NOT_FOUND)

        summary_key = f"sitecheck-explain:{digest}"
        cached = cache.get(summary_key)
        if cached is not None:
            return Response(cached)
        if not getattr(settings, "GEMINI_API_KEY", ""):
            return Response({"summary": None})

        lock_key = f"{summary_key}:lock"
        if not cache.add(lock_key, 1, EXPLAIN_LOCK_SECONDS):
            return Response({"status": "pending"}, status=status.HTTP_202_ACCEPTED)
        try:
            payload = summarise(result, strategy, lang)
            cache.set(summary_key, payload, CACHE_SECONDS)
        except Exception as error:  # noqa: BLE001 - no summary is fine, a 500 is not
            logger.warning("AI summary failed for %s (%s): %s", url, strategy, error)
            payload = {"summary": None}
            cache.set(summary_key, payload, EXPLAIN_FAILURE_SECONDS)
        finally:
            cache.delete(lock_key)
        return Response(payload)


class SiteCheckCompareAPIView(APIView):
    """An AI comparison of the visitor's site with a competitor's.

    Both sites have just been checked the usual way; this reads the two
    results from the check cache and never runs a check itself. It answers
    like the summary: 404 {"error": "expired"} when a result is no longer
    cached, 202 while another request is writing the same comparison, and
    {"summary": null} when there is no text (feature off, Gemini failing).
    The verdict and what it is made of (scorecard()) are in every 200 answer.
    """

    throttle_classes = [SiteCheckExplainThrottle, SiteCheckExplainGlobalThrottle]
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        serializer = SiteCheckCompareSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        strategy, lang = data["strategy"], data["lang"]

        own_digest = check_digest(data["url"], strategy, lang)
        competitor_digest = check_digest(data["competitor"], strategy, lang)
        own = cache.get(f"sitecheck:{own_digest}")
        competitor = cache.get(f"sitecheck:{competitor_digest}")
        if own is None or competitor is None:
            return Response({"error": "expired"}, status=status.HTTP_404_NOT_FOUND)

        compare_key = f"sitecheck-compare:{own_digest}:{competitor_digest}"
        cached = cache.get(compare_key)
        if cached is not None:
            return Response(cached)
        # The verdict and what it is made of: measured, so always there,
        # with or without the AI's text.
        card = scorecard(own, competitor)
        if not getattr(settings, "GEMINI_API_KEY", ""):
            return Response({"summary": None, **card})

        lock_key = f"{compare_key}:lock"
        if not cache.add(lock_key, 1, EXPLAIN_LOCK_SECONDS):
            return Response({"status": "pending"}, status=status.HTTP_202_ACCEPTED)
        try:
            payload = {**compare(own, competitor, strategy, lang), **card}
            cache.set(compare_key, payload, CACHE_SECONDS)
        except Exception as error:  # noqa: BLE001 - no comparison is fine, a 500 is not
            logger.warning("AI comparison failed (%s): %s", strategy, error)
            payload = {"summary": None, **card}
            cache.set(compare_key, payload, EXPLAIN_FAILURE_SECONDS)
        finally:
            cache.delete(lock_key)
        return Response(payload)
