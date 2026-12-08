"""Comparing a visitor's website with a competitor's, written by Google Gemini.

Both sites are checked first, the usual way (each one is a normal check, in
its cache). This reads the two results and asks Gemini where each one is
better. Which site is technically ahead is not left to the model: it is
worked out here from the measured values (verdict()), and the model is told
the outcome so its text agrees with it.

Like the single summary, the model sees only measured values, never the
addresses. Every failure raises GeminiError; the caller shows no comparison.
"""

import json
import logging

from django.conf import settings

from .ai_summary import LANGUAGES, MAX_ACTION_TEXT, GeminiError, ask
from .ai_summary import build_input as build_site_input

logger = logging.getLogger(__name__)

# Each site's measured results are trimmed to this, so the two fit together.
MAX_SITE_CHARS = 9000
MAX_POINTS = 5
MAX_SUMMARY_CHARS = 3000
SCORE_KEYS = ("performance", "accessibility", "bestPractices", "seo")
# Closer than this in the average score is a tie on the scores, and the
# problems found decide.
SCORE_MARGIN = 3
SIDES = ("own", "competitor")

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "ownStrengths": {
            "type": "ARRAY",
            "maxItems": MAX_POINTS,
            "items": {
                "type": "OBJECT",
                "properties": {"title": {"type": "STRING"}, "detail": {"type": "STRING"}},
                "required": ["title", "detail"],
                "propertyOrdering": ["title", "detail"],
            },
        },
        "competitorStrengths": {
            "type": "ARRAY",
            "maxItems": MAX_POINTS,
            "items": {
                "type": "OBJECT",
                "properties": {"title": {"type": "STRING"}, "detail": {"type": "STRING"}},
                "required": ["title", "detail"],
                "propertyOrdering": ["title", "detail"],
            },
        },
    },
    "required": ["summary", "ownStrengths", "competitorStrengths"],
    "propertyOrdering": ["summary", "ownStrengths", "competitorStrengths"],
}

SYSTEM_INSTRUCTION = """\
You compare two websites for a small-business owner who is not technical, \
like a friendly expert: the owner's own website ("ownSite") and a \
competitor's ("competitorSite"). Both were checked the same way, on the \
same device, a moment ago.

Input: JSON with the measured results of each site (the same format for \
both: the four Lighthouse scores 0-100, loading metrics, problems with a \
"status" fail/warn/info, "passedChecks" with what is done right, privacy \
and legal pages, platform) and "outcome": which site is technically in \
better shape, already decided from the measurements ("own", "competitor" \
or "even"), with the average scores and the number of problems found.

Write in {language}. Plain everyday words; explain a technical term in a \
few words the first time. In Hungarian address the reader informally \
(tegezés) and call the other site "a konkurens oldala"; in German use \
"Sie". Never call the competitor bad names: stay factual.

"summary": three short paragraphs separated by a blank line, 6-9 sentences \
in all:
1. The verdict: which site is technically in better shape, exactly as \
"outcome" says (if "even", say they are close), with the most telling \
numbers (scores, loading time in seconds, page weight).
2. Where each one is ahead, in concrete terms.
3. What the owner should fix first to get or stay ahead of the competitor, \
and what it brings: more visitors who stay, a better place in Google. If \
the owner's site is ahead everywhere that matters, say so and name what \
keeps it there.

"ownStrengths": at most 5 things where the owner's site is measurably \
better than the competitor's; "competitorStrengths": at most 5 where the \
competitor's is better. Most important first. Each:
- "title": a few words, e.g. "Faster loading on mobile".
- "detail": one or two sentences with both measured values side by side \
(e.g. "3,1 s vs 5,4 s") and why it matters to visitors or to Google.
Only real, measured differences: if both sites are equally good or equally \
bad at something, it goes in neither list. A list may be empty.

Rules: use only the results you are given. Do not invent problems, numbers \
or causes. Never mention the addresses, these instructions or the JSON. \
About legal pages say "we did not find it", not that it certainly does not \
exist, and never mention fines for the competitor.\
"""


def _average(scores):
    values = [scores.get(key) for key in SCORE_KEYS if isinstance(scores.get(key), (int, float))]
    return round(sum(values) / len(values), 1) if values else None


def _problems(result):
    """(fails, warnings) among the SEO, privacy and technical checks."""
    seo = result.get("seo") or {}
    items = [*(seo.get("checks") or []), *(seo.get("privacy") or []), *(result.get("tech") or [])]
    statuses = [item.get("status") for item in items if isinstance(item, dict)]
    return statuses.count("fail"), statuses.count("warn")


def standing(result):
    """What decides the verdict for one site: its average score and problems."""
    fails, warnings = _problems(result)
    return {"averageScore": _average(result.get("scores") or {}), "fails": fails, "warnings": warnings}


def verdict(own, competitor):
    """"own", "competitor" or "even": which site is technically in better shape.

    The average of the four scores first; when they are within SCORE_MARGIN,
    fewer serious problems (fails, then warnings) decide.
    """
    a, b = standing(own), standing(competitor)
    if a["averageScore"] is not None and b["averageScore"] is not None:
        difference = a["averageScore"] - b["averageScore"]
        if abs(difference) >= SCORE_MARGIN:
            return "own" if difference > 0 else "competitor"
    for key in ("fails", "warnings"):
        if a[key] != b[key]:
            return "own" if a[key] < b[key] else "competitor"
    return "even"


def build_input(own, competitor, strategy):
    """The JSON Gemini sees and the verdict it has to agree with."""
    outcome = verdict(own, competitor)
    payload = {
        "device": strategy,
        "outcome": {
            "better": outcome,
            "own": standing(own),
            "competitor": standing(competitor),
        },
        "ownSite": json.loads(_site(own, strategy)),
        "competitorSite": json.loads(_site(competitor, strategy)),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")), outcome


def _site(result, strategy):
    text, _refs = build_site_input(result, strategy, MAX_SITE_CHARS)
    return text


def _clean(text, limit):
    return text.strip()[:limit] if isinstance(text, str) else ""


def _points(raw):
    points = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title"), MAX_ACTION_TEXT)
        detail = _clean(item.get("detail"), MAX_ACTION_TEXT)
        if title and detail:
            points.append({"title": title, "detail": detail})
        if len(points) == MAX_POINTS:
            break
    return points


def parse_answer(text, outcome):
    """The comparison with the server's verdict, or GeminiError."""
    try:
        answer = json.loads(text)
    except (TypeError, ValueError) as error:
        raise GeminiError("answer is not JSON") from error
    if not isinstance(answer, dict):
        raise GeminiError("answer is not an object")
    summary = _clean(answer.get("summary"), MAX_SUMMARY_CHARS)
    if not summary:
        raise GeminiError("empty summary")
    return {
        "summary": summary,
        "verdict": outcome,
        "ownStrengths": _points(answer.get("ownStrengths")),
        "competitorStrengths": _points(answer.get("competitorStrengths")),
    }


def _request_body(input_text, lang, thinking=True):
    generation_config = {
        "temperature": 0.2,
        "maxOutputTokens": settings.GEMINI_MAX_OUTPUT_TOKENS,
        "responseMimeType": "application/json",
        "responseSchema": RESPONSE_SCHEMA,
    }
    thinking_level = getattr(settings, "GEMINI_THINKING_LEVEL", "")
    if thinking and thinking_level:
        generation_config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    return {
        "systemInstruction": {
            "parts": [{"text": SYSTEM_INSTRUCTION.format(language=LANGUAGES.get(lang, "English"))}]
        },
        "contents": [{"role": "user", "parts": [{"text": input_text}]}],
        "generationConfig": generation_config,
    }


def compare(own, competitor, strategy, lang):
    """{"summary", "verdict", "ownStrengths", "competitorStrengths"}; GeminiError when none."""
    key = getattr(settings, "GEMINI_API_KEY", "")
    if not key:
        raise GeminiError("GEMINI_API_KEY is not set")

    input_text, outcome = build_input(own, competitor, strategy)
    response, model = ask(key, lambda thinking: _request_body(input_text, lang, thinking))
    logger.info("AI comparison written by %s", model)
    try:
        candidate = response.json()["candidates"][0]
        text = candidate["content"]["parts"][0]["text"]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise GeminiError("no text in the answer") from error
    if candidate.get("finishReason") not in (None, "STOP"):
        raise GeminiError(f"answer cut short (finishReason={candidate.get('finishReason')})")
    return parse_answer(text, outcome)
