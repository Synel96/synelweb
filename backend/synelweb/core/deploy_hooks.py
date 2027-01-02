"""Trigger a Vercel deploy hook whenever admin-editable content changes.

The frontend is a statically prerendered site: services, reviews and blog
posts are baked into the build at deploy time. Without this, an admin
approving a review or publishing a new service/blog post would not show up
on the live site until someone manually redeployed. Wiring this into the
Django signals (see `core/signals.py`) means any add/edit/delete of that
content kicks off a fresh Vercel build automatically.
"""

import logging
import threading
import time

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_DEBOUNCE_CACHE_KEY = "vercel_deploy_hook:last_triggered"
# Set while a follow-up build is scheduled for the end of the debounce window.
_PENDING_CACHE_KEY = "vercel_deploy_hook:pending"


def trigger_vercel_deploy(reason):
    """Fire the configured Vercel deploy hook, debounced, on a background thread.

    Safe to call from request/admin code: never raises, and never blocks the
    caller on the network request.
    """
    hook_url = getattr(settings, "VERCEL_DEPLOY_HOOK_URL", "")
    if not hook_url:
        logger.debug("VERCEL_DEPLOY_HOOK_URL not set; skipping deploy trigger for %s", reason)
        return

    debounce_seconds = getattr(settings, "VERCEL_DEPLOY_HOOK_DEBOUNCE_SECONDS", 30)
    # cache.add only succeeds if the key isn't already set, so this doubles as a lock:
    # rapid-fire saves (e.g. bulk review approval) collapse into few deploys.
    if debounce_seconds > 0 and not cache.add(_DEBOUNCE_CACHE_KEY, True, timeout=debounce_seconds):
        # The build started moments ago may already have read the content
        # before this change, so dropping it would leave the site stale. Build
        # once more when the window ends instead: however many saves come in
        # meanwhile, they share that one follow-up build, and the last change
        # always reaches the site.
        if cache.add(_PENDING_CACHE_KEY, True, timeout=debounce_seconds * 2 + 10):
            timer = threading.Timer(debounce_seconds, _send_pending, args=(hook_url, reason, debounce_seconds))
            timer.daemon = True
            timer.start()
            logger.info("Vercel deploy for %s scheduled in %ss (one ran moments ago)", reason, debounce_seconds)
        else:
            logger.info("Vercel deploy for %s joins the one already scheduled", reason)
        return

    thread = threading.Thread(target=_send_deploy_hook, args=(hook_url, reason), daemon=True)
    thread.start()


def _send_pending(hook_url, reason, debounce_seconds):
    """The follow-up build: opens a new window so saves after it schedule another."""
    cache.delete(_PENDING_CACHE_KEY)
    cache.set(_DEBOUNCE_CACHE_KEY, True, timeout=debounce_seconds)
    _send_deploy_hook(hook_url, f"{reason} (follow-up)")


def _send_deploy_hook(hook_url, reason):
    started = time.monotonic()
    try:
        response = requests.post(hook_url, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        logger.exception("Vercel deploy hook request failed (reason=%s)", reason)
        return
    logger.info(
        "Triggered Vercel deploy (reason=%s, status=%s, took=%.2fs)",
        reason,
        response.status_code,
        time.monotonic() - started,
    )
