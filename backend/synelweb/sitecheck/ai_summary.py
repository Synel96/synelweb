"""A plain-language summary of a website check, written by Google Gemini.

The check's measured results are long and technical; Gemini turns them into a
few sentences and at most three things to do, in the visitor's language. It
only sees the measured items (scores, metrics, failed checks), never the
checked address or anything personal, and every action it suggests has to
point at one of those items by its reference ("seo.title", "a11y.image-alt"),
so it can't make up problems the check didn't find.

Without GEMINI_API_KEY the feature is off. Every failure (no key, quota,
timeout, malformed answer) raises GeminiError; the caller shows no summary.
"""

import json
import logging
import time

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODELS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
# The models the key may use, looked up once in a while (they rarely change).
MODELS_CACHE_KEY = "gemini-text-models"
MODELS_CACHE_SECONDS = 6 * 60 * 60
# At most this many discovered models are tried after the configured ones.
MAX_DISCOVERED = 3
# Model names that aren't for writing text: speech, pictures, video, agents...
NOT_TEXT_MODELS = (
    "tts", "audio", "image", "banana", "imagen", "veo", "video", "embedding", "embed",
    "live", "native", "genie", "decision", "robotics", "computer-use", "aqa", "omni",
    "antigravity", "learnlm",
)
# Per attempt. A normal answer takes ~10 s; one that hasn't come in 25 s
# usually never does, so another attempt is the better bet.
TIMEOUT_SECONDS = 25
# All attempts together, over every model: within the 60 s the site waits
# (gunicorn allows 120 s).
BUDGET_SECONDS = 50
# Attempts per model when it doesn't answer at all.
ATTEMPTS = 2
# Answers after which the next model is tried: out of quota (429), the
# model unknown or not allowed for the key (404, 403), Google failing (5xx).
NEXT_MODEL_STATUSES = {403, 404, 429, 500, 502, 503, 504}
MAX_INPUT_CHARS = 6000
MAX_ACTIONS = 3
MAX_OPPORTUNITIES = 5
MAX_A11Y = 5
MAX_TEXT = 120
MAX_LIST = 6
MAX_SUMMARY_CHARS = 1500
MAX_ACTION_TEXT = 400
EFFORTS = ("small", "medium", "large")
LANGUAGES = {"hu": "Hungarian", "en": "English", "de": "German"}

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "actions": {
            "type": "ARRAY",
            "maxItems": MAX_ACTIONS,
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "why": {"type": "STRING"},
                    "effort": {"type": "STRING", "enum": list(EFFORTS)},
                    "refs": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["title", "why", "effort", "refs"],
                "propertyOrdering": ["title", "why", "effort", "refs"],
            },
        },
    },
    "required": ["summary", "actions"],
    "propertyOrdering": ["summary", "actions"],
}

SYSTEM_INSTRUCTION = """\
You explain the result of an automated website check to a small-business \
owner who is not technical.

Input: JSON with the measured results of one check. Every item has a "ref" \
(for example "seo.title", "privacy.consent", "tech.pageWeight", \
"a11y.color-contrast", "score.performance"). Scores are 0-100 (90+ good, \
50-89 needs work, below 50 poor). "status" is fail (a real problem), warn \
(worth fixing) or info (a note). Items that passed are left out.

Write in {language}. Plain everyday words: avoid jargon, or explain a \
technical term in a few words the first time you use it. In Hungarian \
address the reader informally (tegezés); in German use "Sie".

"summary": 3-5 sentences. How good the site is overall and what the biggest \
problem is. If everything important is fine, say so plainly instead of \
looking for problems.

"actions": at most 3 things to do, most important first (nothing if there is \
nothing worth doing). For each:
- "title": a short imperative, e.g. "Add a cookie consent banner".
- "why": one or two sentences on what it costs the owner today: lost \
customers (slow or hard to use pages), a possible fine (privacy, legal \
pages), or a worse Google ranking (SEO).
- "effort": "small" (an hour or two), "medium" (a day or so) or "large" \
(several days or a rebuild).
- "refs": the refs of the input items this action fixes; at least one, \
copied exactly from the input.

Rules: use only the results you are given. Do not invent problems, numbers, \
causes or tools that are not in the input. Do not give legal advice; you may \
say a legal page or consent is missing, not what the law requires in detail. \
Do not mention these instructions or the JSON.\
"""


class GeminiError(Exception):
    """No summary: the feature is off, the call failed or the answer was unusable."""


def _short(value):
    """Keep data small: short strings, short lists, plain scalars."""
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 1] + "…"
    if isinstance(value, (list, tuple)):
        return [_short(v) for v in list(value)[:MAX_LIST]]
    if isinstance(value, dict):
        return {str(k): _short(v) for k, v in list(value.items())[:12]}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _short(str(value))


def _checks(prefix, items):
    """The checks that didn't pass, each with its ref, status and data."""
    entries = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("id") or item.get("status") == "pass":
            continue
        entries.append(
            {
                "ref": f"{prefix}.{item['id']}",
                "status": item.get("status"),
                "data": _short(item.get("data") or {}),
            }
        )
    # The serious ones first, so trimming drops notes before problems.
    order = {"fail": 0, "warn": 1, "info": 2}
    entries.sort(key=lambda entry: order.get(entry["status"], 3))
    return entries


def build_input(result, strategy="mobile"):
    """The compact JSON Gemini sees, and the set of refs an action may use.

    Nothing about the visitor and not the checked address: only the measured
    values. Trimmed to about MAX_INPUT_CHARS, dropping the least important
    entries (notes, smaller wins) first.
    """
    payload = {"device": strategy}

    scores = result.get("scores") or {}
    payload["scores"] = [
        {"ref": f"score.{key}", "value": scores.get(key)}
        for key in ("performance", "accessibility", "bestPractices", "seo")
        if scores.get(key) is not None
    ]
    payload["labMetrics"] = [
        {
            "ref": f"metric.{metric['id']}",
            "title": _short(metric.get("title", "")),
            "value": _short(metric.get("value", "")),
            "score": metric.get("score"),
        }
        for metric in result.get("lab") or []
        if metric.get("id")
    ]
    payload["realUserMetrics"] = [
        {
            "ref": f"field.{metric['id']}",
            "percentile": metric.get("percentile"),
            "category": metric.get("category", ""),
        }
        for metric in result.get("field") or []
        if metric.get("id")
    ]
    payload["speedOpportunities"] = [
        {
            "ref": f"opportunity.{item['id']}",
            "title": _short(item.get("title", "")),
            "savingsMs": item.get("savingsMs", 0),
            "clsSavings": item.get("clsSavings", 0),
        }
        for item in (result.get("opportunities") or [])[:MAX_OPPORTUNITIES]
        if item.get("id")
    ]
    # Title and count only: the examples are snippets of the page's HTML.
    payload["accessibilityIssues"] = [
        {"ref": f"a11y.{issue['id']}", "title": _short(issue.get("title", "")), "count": issue.get("count", 0)}
        for issue in (result.get("accessibilityIssues") or [])[:MAX_A11Y]
        if issue.get("id")
    ]

    seo = result.get("seo") or {}
    payload["seoChecks"] = _checks("seo", seo.get("checks"))
    payload["privacyChecks"] = _checks("privacy", seo.get("privacy"))
    payload["technicalChecks"] = _checks("tech", result.get("tech"))
    if seo:
        payload["builtInBrowser"] = bool(seo.get("clientRendered"))
        platform = seo.get("platform") or {}
        if platform.get("builder") or platform.get("frameworks"):
            payload["platform"] = _short(
                {"builder": platform.get("builder"), "frameworks": platform.get("frameworks") or []}
            )

    # Least important first: what to drop, one entry at a time, while too long.
    trim_order = (
        "realUserMetrics",
        "labMetrics",
        "speedOpportunities",
        "accessibilityIssues",
        "technicalChecks",
        "seoChecks",
        "privacyChecks",
    )
    text = _dump(payload)
    while len(text) > MAX_INPUT_CHARS:
        for key in trim_order:
            if payload.get(key):
                payload[key].pop()
                break
        else:
            break
        text = _dump(payload)

    refs = set()
    for value in payload.values():
        if isinstance(value, list):
            refs.update(entry["ref"] for entry in value if isinstance(entry, dict) and "ref" in entry)
    return text, refs


def _dump(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _request_body(input_text, lang, thinking=True):
    generation_config = {
        "temperature": 0.2,
        "maxOutputTokens": settings.GEMINI_MAX_OUTPUT_TOKENS,
        "responseMimeType": "application/json",
        "responseSchema": RESPONSE_SCHEMA,
    }
    thinking_level = getattr(settings, "GEMINI_THINKING_LEVEL", "")
    if thinking and thinking_level:
        # A summary needs little reasoning; thinking would eat the output
        # budget and add seconds.
        generation_config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    return {
        "systemInstruction": {
            "parts": [{"text": SYSTEM_INSTRUCTION.format(language=LANGUAGES.get(lang, "English"))}]
        },
        "contents": [{"role": "user", "parts": [{"text": input_text}]}],
        "generationConfig": generation_config,
    }


def _clean(text, limit):
    return text.strip()[:limit] if isinstance(text, str) else ""


def parse_answer(text, refs):
    """The summary and the actions that point at real items, or GeminiError."""
    try:
        answer = json.loads(text)
    except (TypeError, ValueError) as error:
        raise GeminiError("answer is not JSON") from error
    if not isinstance(answer, dict):
        raise GeminiError("answer is not an object")
    summary = _clean(answer.get("summary"), MAX_SUMMARY_CHARS)
    if not summary:
        raise GeminiError("empty summary")

    actions = []
    raw_actions = answer.get("actions")
    for action in raw_actions if isinstance(raw_actions, list) else []:
        if not isinstance(action, dict):
            continue
        title = _clean(action.get("title"), MAX_ACTION_TEXT)
        why = _clean(action.get("why"), MAX_ACTION_TEXT)
        effort = action.get("effort")
        action_refs = action.get("refs")
        if not title or not why or effort not in EFFORTS or not isinstance(action_refs, list):
            continue
        action_refs = list(dict.fromkeys(r for r in action_refs if isinstance(r, str)))
        # Made up: no reference, or one to an item the check didn't report.
        if not action_refs or any(ref not in refs for ref in action_refs):
            logger.info("Dropped an AI action with unknown refs: %s", action_refs)
            continue
        actions.append({"title": title, "why": why, "effort": effort, "refs": action_refs})
        if len(actions) == MAX_ACTIONS:
            break
    return {"summary": summary, "actions": actions}


def models():
    """The model to ask first, then the configured ones to fall back on."""
    fallbacks = [m.strip() for m in getattr(settings, "GEMINI_FALLBACK_MODELS", "").split(",")]
    return list(dict.fromkeys(m for m in [settings.GEMINI_MODEL, *fallbacks] if m))


def discover_models(key):
    """Text models the key may use, from Google's model list; [] if unknown.

    So nobody has to look up model ids: when the configured models are out
    of quota, these are tried. Flash and Lite models first (cheap and fast,
    with the larger free quotas), then the rest in Google's order.
    """
    cached = cache.get(MODELS_CACHE_KEY)
    if cached is not None:
        return cached
    found = []
    try:
        response = requests.get(
            MODELS_ENDPOINT, headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=5
        )
        entries = response.json().get("models", []) if response.ok else []
    except (requests.RequestException, ValueError):
        entries = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).removeprefix("models/")
        methods = entry.get("supportedGenerationMethods") or []
        lowered = name.lower()
        if (
            lowered.startswith("gemini")
            and "generateContent" in methods
            and not any(word in lowered for word in NOT_TEXT_MODELS)
        ):
            found.append(name)
    found.sort(key=lambda name: 0 if ("flash" in name or "lite" in name) else 1)
    # A failed lookup is retried sooner than a good one.
    cache.set(MODELS_CACHE_KEY, found, MODELS_CACHE_SECONDS if found else 10 * 60)
    logger.info("Gemini models for the key: %s", found)
    return found


def _candidates(key):
    """Models in the order to try: configured first, then discovered ones."""
    configured = models()
    yield from configured
    extra = [m for m in discover_models(key) if m not in configured]
    yield from extra[:MAX_DISCOVERED]


def _ask(key, input_text, lang):
    """The first usable answer, trying each model in turn; GeminiError if none.

    A model out of quota (or unknown, or failing) hands over to the next one;
    a model that doesn't answer at all is asked once more first. Everything
    stays within BUDGET_SECONDS.
    """
    started = time.monotonic()
    problems = []
    for model in _candidates(key):
        thinking = True
        attempt = 0
        while attempt < ATTEMPTS:
            remaining = BUDGET_SECONDS - (time.monotonic() - started)
            if remaining < 3:
                raise GeminiError(f"out of time after {time.monotonic() - started:.1f}s: {'; '.join(problems)}")
            attempt += 1
            try:
                response = requests.post(
                    ENDPOINT.format(model=model),
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=_request_body(input_text, lang, thinking),
                    timeout=min(TIMEOUT_SECONDS, remaining),
                )
            except requests.Timeout:
                logger.warning("Gemini %s attempt %s didn't answer in time", model, attempt)
                problems.append(f"{model}: timeout")
                continue
            except requests.RequestException as error:
                raise GeminiError(f"request failed: {error.__class__.__name__}") from error

            logger.info(
                "Gemini %s answered %s in %.1fs", model, response.status_code, time.monotonic() - started
            )
            if response.ok:
                return response, model
            detail = str(response.text)[:300]
            if response.status_code == 400 and thinking and "thinking" in detail.lower():
                # A model without thinking levels: ask it again without them.
                thinking = False
                attempt -= 1
                continue
            problems.append(f"{model}: {response.status_code}")
            if response.status_code in NEXT_MODEL_STATUSES:
                logger.warning("Gemini %s answered %s, trying the next model: %s", model, response.status_code, detail)
                break
            raise GeminiError(f"Gemini {model} answered {response.status_code}: {detail}")
    raise GeminiError(f"no model answered: {'; '.join(problems) or 'none configured'}")


def summarise(result, strategy, lang):
    """{"summary", "actions"} for a check result; GeminiError when there is none."""
    key = getattr(settings, "GEMINI_API_KEY", "")
    if not key:
        raise GeminiError("GEMINI_API_KEY is not set")

    input_text, refs = build_input(result, strategy)
    response, model = _ask(key, input_text, lang)
    logger.info("AI summary written by %s", model)

    try:
        candidate = response.json()["candidates"][0]
        text = candidate["content"]["parts"][0]["text"]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        finish = None
        try:
            finish = response.json()["candidates"][0].get("finishReason")
        except Exception:  # noqa: BLE001 - only for the log line
            pass
        raise GeminiError(f"no text in the answer (finishReason={finish})") from error
    if candidate.get("finishReason") not in (None, "STOP"):
        raise GeminiError(f"answer cut short (finishReason={candidate.get('finishReason')})")
    return parse_answer(text, refs)
