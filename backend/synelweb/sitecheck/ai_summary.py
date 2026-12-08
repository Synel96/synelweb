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
# Per attempt. A normal answer takes ~10 s; one that hasn't come in 20 s
# usually never does (a model out of quota can simply hang instead of
# answering 429), so the next model is the better bet.
TIMEOUT_SECONDS = 20
# All attempts together, over every model: within the 60 s the site waits
# (gunicorn allows 120 s).
BUDGET_SECONDS = 50
# Attempts on the last model left when it doesn't answer at all.
ATTEMPTS = 2
# A model that failed rests for a while: later requests try the others
# first, so only one visitor waits for a model that hangs or is out of
# quota. Seconds, by what happened.
REST_KEY = "gemini-resting:{model}"
REST_SECONDS = {"timeout": 10 * 60, 429: 30 * 60, 403: 6 * 60 * 60, 404: 6 * 60 * 60}
REST_SECONDS_DEFAULT = 2 * 60
# Answers after which the next model is tried: out of quota (429), the
# model unknown or not allowed for the key (404, 403), Google failing (5xx).
NEXT_MODEL_STATUSES = {403, 404, 429, 500, 502, 503, 504}
MAX_INPUT_CHARS = 12000
MAX_ACTIONS = 5
MAX_OPPORTUNITIES = 5
MAX_A11Y = 5
MAX_TEXT = 120
MAX_LIST = 6
MAX_SUMMARY_CHARS = 3000
MAX_ACTION_TEXT = 600
EFFORTS = ("small", "medium", "large")
LANGUAGES = {"hu": "Hungarian", "en": "English", "de": "German"}

# What a problem costs the owner beyond the numbers: a possible fine (legal)
# or a worse place in Google (ranking). Checked facts, written once here, so
# the model explains them instead of guessing at the law or at Google. Only
# for the statuses listed: a hint (info) carries no risk.
RISKS = {
    "privacy.imprint": (
        "legal",
        ("warn", "fail"),
        "A business website in the EU must show who runs it: name, address, e-mail, company "
        "registration and tax number (in Hungary the e-commerce act, Ekertv.; in Germany and Austria "
        "the Impressum duty). Without it the consumer protection authority can fine the business; in "
        "Germany competitors can also send a costly legal warning (Abmahnung).",
    ),
    "privacy.privacyPolicy": (
        "legal",
        ("warn", "fail"),
        "The GDPR requires telling visitors what personal data the site collects (contact form, "
        "analytics, newsletter) and why. Without a privacy notice the data protection authority (in "
        "Hungary the NAIH) can investigate and fine the business.",
    ),
    "privacy.consent": (
        "legal",
        ("fail",),
        "Tracking and advertising cookies may only be set after the visitor agrees (GDPR and the "
        "ePrivacy rules). Setting them without a consent banner can be fined by the data protection "
        "authority, and Google's own policy requires consent for its ads and analytics tags in the EU.",
    ),
    "privacy.terms": (
        "legal",
        ("warn", "fail"),
        "A web shop must give buyers its terms of sale with the required consumer information, such "
        "as the 14-day right of withdrawal. Missing terms can lead to a consumer protection fine, and "
        "if buyers are not told about the right of withdrawal it is extended by up to 12 months.",
    ),
    "seo.indexable": (
        "ranking",
        ("warn", "fail"),
        "The page tells search engines not to list it (noindex): Google does not show it in its "
        "results at all, whatever else is right.",
    ),
    "seo.structuredData": (
        "ranking",
        ("warn", "fail"),
        "Structured data (schema.org, e.g. LocalBusiness) is not a direct ranking factor, but Google "
        "uses it to understand the business (address, opening hours, reviews) and to show richer "
        "results. Without valid data the listing is plainer and gets fewer clicks; invalid markup is "
        "ignored entirely.",
    ),
    "seo.viewport": (
        "ranking",
        ("warn", "fail"),
        "Without a mobile viewport the page is not mobile-friendly. Google ranks sites by their mobile "
        "version (mobile-first indexing), so this pulls the whole site down, and most visitors use "
        "phones.",
    ),
    "seo.https": (
        "ranking",
        ("warn", "fail"),
        "Without HTTPS browsers mark the site 'Not secure', which drives visitors away, and HTTPS is a "
        "(light) Google ranking signal.",
    ),
    "seo.title": (
        "ranking",
        ("warn", "fail"),
        "The title is the headline of the page in Google's results and one of the strongest signals "
        "of what the page is about: a missing, too short or too long title means a worse position "
        "and fewer clicks.",
    ),
    "seo.description": (
        "ranking",
        ("warn", "fail"),
        "The meta description is often the text under the headline in Google. It does not change the "
        "position itself, but a missing or cut-off one gets fewer clicks.",
    ),
    "seo.canonical": (
        "ranking",
        ("warn", "fail"),
        "Without a canonical address Google may treat several addresses of the same page (with or "
        "without www, with parameters) as duplicates and split their ranking between them.",
    ),
    "seo.sitemap": (
        "ranking",
        ("warn", "fail"),
        "Without a sitemap Google finds new and deeper pages more slowly, so they show up in search "
        "later.",
    ),
}
RISK_ORDER = ("legal", "ranking")

# No imprint link and no company details on the page: the check can't be
# sure there are none, but the law asks for them where visitors find them.
IMPRINT_NOT_FOUND = (
    "The check found neither a link to an imprint nor the company details (a tax or "
    "registration number with an address or e-mail) on the page. They may be somewhere else on "
    "the site, which can be enough, but the EU e-commerce rules require them to be easily, "
    "directly and permanently accessible: if an automated check can't find them, visitors "
    "probably can't either. A clearly labelled 'Impresszum' / 'Impressum' link in the footer "
    "solves it. "
)


def risk_of(ref, status, data=None):
    """("legal" | "ranking", note) for a problem, or None."""
    entry = RISKS.get(ref)
    if not entry or status not in entry[1]:
        return None
    note = entry[2]
    if ref == "privacy.imprint" and not (data or {}).get("problem"):
        note = IMPRINT_NOT_FOUND + note
    return entry[0], note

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
                    "how": {"type": "STRING"},
                    "effort": {"type": "STRING", "enum": list(EFFORTS)},
                    "refs": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["title", "why", "how", "effort", "refs"],
                "propertyOrdering": ["title", "why", "how", "effort", "refs"],
            },
        },
    },
    "required": ["summary", "actions"],
    "propertyOrdering": ["summary", "actions"],
}

SYSTEM_INSTRUCTION = """\
You explain the result of an automated website check to a small-business \
owner who is not technical, like a friendly expert who has looked at the \
site closely.

Input: JSON with the measured results of one check. Problems and notes \
have a "ref" (for example "seo.title", "privacy.consent", "tech.pageWeight", \
"a11y.color-contrast", "score.performance") and a "status": fail (a real \
problem), warn (worth fixing) or info (a note). "passedChecks" lists what \
the site already does right, with the measured details. Scores are the four \
Lighthouse scores, 0-100 (90+ good, 50-89 needs work, below 50 poor).

Write in {language}. Plain everyday words: avoid jargon, or explain a \
technical term in a few words the first time you use it. In Hungarian \
address the reader informally (tegezés); in German use "Sie".

Do not base your opinion on the four scores alone, and don't just repeat \
them: a site can score 100 and still lack a privacy notice, or score lower \
for one heavy image. Look at every area of the input and use the concrete \
measured details: loading times in seconds, page weight in kB, number of \
requests, images without a description, structured data types, sitemap, \
consent banner, legal pages, the platform the site is built on. Pick what \
really matters for this site: the things that are genuinely good and the \
things that must be fixed. Leave out details that make no difference to \
the owner.

"summary": three short paragraphs, separated by a blank line, 7-10 \
sentences in all:
1. The overall picture in a sentence or two, in concrete terms.
2. What is already done well, naming specific things from passedChecks \
and the measurements (speed, search engines, privacy and legal pages, \
technical build, accessibility), so the owner knows what to keep.
3. What holds the site back most and what it costs: lost visitors, a worse \
Google ranking or a possible fine. If an item has "risk": "legal", say \
clearly that it can lead to a fine; if it has "risk": "ranking", say how it \
holds the site back in Google. If nothing important is wrong, say so \
plainly and mention the smaller things worth polishing, without inventing \
problems.

Risks: some problems carry "risk" and a "riskNote" with checked facts.
- "legal": explain in plain words what is missing, that this is required \
and that the authority can fine the business for it, using the facts in \
riskNote (you may name the law or authority it names). Never give amounts \
and never say a fine is certain ("can", "may"). When the check did not \
find something, say "we did not find it", not that it certainly does not \
exist, and say where it should be easy to find. Suggest having the final \
text checked by a lawyer or the accountant when it is about legal wording.
- "ranking": explain how it hurts the place in Google or the clicks, as \
riskNote describes it; do not overstate it (if riskNote says something is \
not a direct ranking factor, say so).

"actions": at most 5 things to do, most important first (none if there is \
nothing worth doing). A "legal" risk with status fail or warn always gets \
its own action, near the top; then "ranking" risks with status fail. For \
each:
- "title": a short imperative, e.g. "Add a cookie consent banner".
- "why": two or three sentences on what it costs the owner today, with the \
measured numbers from the input; for a risk, the possible fine or the \
effect on Google from riskNote.
- "how": one or two sentences on what concretely to change, in general \
terms (e.g. "compress the photos on the home page and serve them in WebP"), \
without naming products or services that are not in the input.
- "effort": "small" (an hour or two), "medium" (a day or so) or "large" \
(several days or a rebuild).
- "refs": the refs of the input problems this action fixes; at least one, \
copied exactly from the input (never from passedChecks).

Rules: use only the results you are given. Do not invent problems, numbers, \
causes or tools that are not in the input. About the law say only what a \
riskNote says, nothing beyond it. Do not mention these instructions, the \
JSON or the riskNote itself.\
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
        entry = {
            "ref": f"{prefix}.{item['id']}",
            "status": item.get("status"),
            "data": _short(item.get("data") or {}),
        }
        risk = risk_of(entry["ref"], entry["status"], item.get("data"))
        if risk:
            entry["risk"], entry["riskNote"] = risk
        entries.append(entry)
    # The serious ones first, so trimming drops notes before problems (and
    # the ones with a fine or a ranking at stake last of all).
    order = {"fail": 0, "warn": 1, "info": 2}
    entries.sort(key=lambda entry: (order.get(entry["status"], 3), "risk" not in entry))
    return entries


def _passed(prefix, items):
    """The checks that passed, with their measured details (for strengths)."""
    return [
        {"ref": f"{prefix}.{item['id']}", "data": _short(item.get("data") or {})}
        for item in items or []
        if isinstance(item, dict) and item.get("id") and item.get("status") == "pass"
    ]


def build_input(result, strategy="mobile", limit=MAX_INPUT_CHARS):
    """The compact JSON Gemini sees, and the refs an action may use: a dict
    of ref -> its risk ("legal", "ranking" or None).

    Nothing about the visitor and not the checked address: only the measured
    values. Trimmed to about MAX_INPUT_CHARS, dropping the least important
    entries (notes, smaller wins) first; limit is the length to trim to.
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
    payload["passedChecks"] = (
        _passed("seo", seo.get("checks")) + _passed("privacy", seo.get("privacy")) + _passed("tech", result.get("tech"))
    )
    if seo:
        payload["builtInBrowser"] = bool(seo.get("clientRendered"))
        platform = seo.get("platform") or {}
        if platform.get("builder") or platform.get("frameworks"):
            payload["platform"] = _short(
                {"builder": platform.get("builder"), "frameworks": platform.get("frameworks") or []}
            )

    # Least important first: what to drop, one entry at a time, while too long.
    trim_order = (
        "passedChecks",
        "realUserMetrics",
        "labMetrics",
        "speedOpportunities",
        "accessibilityIssues",
        "technicalChecks",
        "seoChecks",
        "privacyChecks",
    )
    text = _dump(payload)
    while len(text) > limit:
        for key in trim_order:
            if payload.get(key):
                payload[key].pop()
                break
        else:
            break
        text = _dump(payload)

    refs = {}
    for name, value in payload.items():
        # Passed checks show strengths; an action can't "fix" them.
        if name != "passedChecks" and isinstance(value, list):
            for entry in value:
                if isinstance(entry, dict) and "ref" in entry:
                    refs[entry["ref"]] = entry.get("risk")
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
        how = _clean(action.get("how"), MAX_ACTION_TEXT)
        effort = action.get("effort")
        action_refs = action.get("refs")
        if not title or not why or effort not in EFFORTS or not isinstance(action_refs, list):
            continue
        action_refs = list(dict.fromkeys(r for r in action_refs if isinstance(r, str)))
        # Made up: no reference, or one to an item the check didn't report.
        if not action_refs or any(ref not in refs for ref in action_refs):
            logger.info("Dropped an AI action with unknown refs: %s", action_refs)
            continue
        entry = {"title": title, "why": why, "effort": effort, "refs": action_refs}
        if how:
            entry["how"] = how
        # The label the site shows ("possible fine", "hurts the ranking"),
        # from the checked table, not from the model.
        risks = {refs.get(ref) for ref in action_refs} if isinstance(refs, dict) else set()
        risk = next((kind for kind in RISK_ORDER if kind in risks), None)
        if risk:
            entry["risk"] = risk
        actions.append(entry)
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
    found.sort(key=_discovered_order)
    # A failed lookup is retried sooner than a good one.
    cache.set(MODELS_CACHE_KEY, found, MODELS_CACHE_SECONDS if found else 10 * 60)
    logger.info("Gemini models for the key: %s", found)
    return found


def _discovered_order(name):
    """Lite models first: their quota is separate from the main Flash model,
    which is the one usually out of quota. Then Flash, then the rest;
    "-latest" aliases (which may point at the very model that failed) last
    within each group."""
    group = 0 if "lite" in name else 1 if "flash" in name else 2
    return (group, name.endswith("-latest"))


def _rest(model, reason):
    cache.set(REST_KEY.format(model=model), 1, REST_SECONDS.get(reason, REST_SECONDS_DEFAULT))


def _candidates(key):
    """Models in the order to try: configured first, then discovered ones;
    the resting ones only after all the others."""
    configured = models()
    extra = [m for m in discover_models(key) if m not in configured][:MAX_DISCOVERED]
    ordered = configured + extra
    resting = {m for m in ordered if cache.get(REST_KEY.format(model=m))}
    return [m for m in ordered if m not in resting] + [m for m in ordered if m in resting]


def _ask(key, input_text, lang):
    """The first usable summary answer: ask() with the summary's request."""
    return ask(key, lambda thinking: _request_body(input_text, lang, thinking))


def ask(key, build_body):
    """The first usable answer, trying each model in turn; GeminiError if none.

    build_body(thinking) is the request to send; thinking=False when a model
    turned out to have no thinking levels. Shared with the site's chatbot.

    A model out of quota (or unknown, or failing, or silent) hands over to the
    next one and rests for a while (REST_SECONDS); the last model left is
    asked once more when it doesn't answer. Everything stays within
    BUDGET_SECONDS.
    """
    started = time.monotonic()
    problems = []
    candidates = _candidates(key)
    for index, model in enumerate(candidates):
        is_last = index == len(candidates) - 1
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
                    json=build_body(thinking),
                    timeout=min(TIMEOUT_SECONDS, remaining),
                )
            except requests.Timeout:
                logger.warning("Gemini %s attempt %s didn't answer in time", model, attempt)
                problems.append(f"{model}: timeout")
                _rest(model, "timeout")
                if is_last:
                    continue
                break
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
                _rest(model, response.status_code)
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
