import json
from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from .ai_summary import MAX_INPUT_CHARS, GeminiError, build_input, parse_answer, summarise
from .views import check_digest

URL = "/api/site-check/explain/"
SITE = "https://pelda.hu"

RESULT = {
    "finalUrl": "https://pelda.hu/",
    "scores": {"performance": 48, "accessibility": 91, "bestPractices": 100, "seo": 83},
    "lab": [{"id": "largest-contentful-paint", "title": "LCP", "value": "4,1 s", "score": 0.2}],
    "field": [{"id": "lcp", "percentile": 3200, "category": "AVERAGE"}],
    "opportunities": [
        {"id": "render-blocking-resources", "title": "Render blocking", "savingsMs": 2100, "clsSavings": 0, "value": ""}
    ],
    "accessibilityIssues": [
        {
            "id": "image-alt",
            "title": "Images without alt",
            "description": "…",
            "count": 4,
            "weight": 10,
            "examples": ["<img src=kovacs.janos@pelda.hu>"],
        }
    ],
    "tech": [
        {"id": "pageWeight", "status": "fail", "data": {"kb": 4200, "requests": 90}},
        {"id": "fonts", "status": "pass", "data": {"count": 2, "kb": 40}},
    ],
    "screenshots": {"final": "data:image/jpeg;base64,AAAA", "filmstrip": []},
    "seo": {
        "finalUrl": "https://pelda.hu/",
        "checks": [
            {"id": "title", "status": "warn", "data": {"length": 12}},
            {"id": "h1", "status": "pass", "data": {"count": 1}},
        ],
        "privacy": [
            {"id": "consent", "status": "fail", "data": {"tracking": 2, "found": False}},
            {"id": "privacyPolicy", "status": "pass", "data": {}},
        ],
        "platform": {"builder": "WordPress", "frameworks": [], "addons": [], "theme": None, "kind": "builder"},
        "clientRendered": False,
    },
}

GOOD_ANSWER = {
    "summary": "Az oldal lassú, és sütifigyelmeztetés nélkül követi a látogatókat.",
    "actions": [
        {"title": "Tegyen ki sütibannert", "why": "Bírság kockázata.", "effort": "small", "refs": ["privacy.consent"]},
        {"title": "Gyorsítsa az oldalt", "why": "Elvesző ügyfelek.", "effort": "medium", "refs": ["tech.pageWeight", "score.performance"]},
        {"title": "Javítsa a címet", "why": "Rosszabb Google-helyezés.", "effort": "small", "refs": ["seo.title"]},
    ],
}


def gemini_response(answer, status_code=200, finish="STOP"):
    text = answer if isinstance(answer, str) else json.dumps(answer)
    body = {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]}
    return mock.Mock(ok=200 <= status_code < 300, status_code=status_code, json=lambda: body)


class BuildInputTests(SimpleTestCase):
    def test_passed_checks_are_listed_as_strengths_with_their_details(self):
        text, _refs = build_input(RESULT, "mobile")

        passed = {entry["ref"]: entry["data"] for entry in json.loads(text)["passedChecks"]}
        self.assertEqual(passed["tech.fonts"], {"count": 2, "kb": 40})
        self.assertEqual(passed["seo.h1"], {"count": 1})
        self.assertIn("privacy.privacyPolicy", passed)

    def test_refs_for_every_measured_item_but_not_passed_checks(self):
        _text, refs = build_input(RESULT, "mobile")

        self.assertEqual(
            set(refs),
            {
                "score.performance",
                "score.accessibility",
                "score.bestPractices",
                "score.seo",
                "metric.largest-contentful-paint",
                "field.lcp",
                "opportunity.render-blocking-resources",
                "a11y.image-alt",
                "seo.title",
                "privacy.consent",
                "tech.pageWeight",
            },
        )

    def test_leaves_out_the_address_html_examples_and_screenshots(self):
        text, _refs = build_input(RESULT, "mobile")

        self.assertNotIn("pelda.hu", text)
        self.assertNotIn("kovacs", text)
        self.assertNotIn("base64", text)
        self.assertEqual(json.loads(text)["device"], "mobile")

    def test_long_input_is_trimmed_and_keeps_the_problems(self):
        big = {
            **RESULT,
            "tech": [{"id": f"t{n}", "status": "info", "data": {"note": "x" * 100}} for n in range(80)],
        }
        text, refs = build_input(big, "desktop")

        self.assertLessEqual(len(text), MAX_INPUT_CHARS)
        self.assertIn("privacy.consent", refs)
        self.assertIn("seo.title", refs)


class RiskTests(SimpleTestCase):
    RESULT = {
        "seo": {
            "checks": [
                {"id": "structuredData", "status": "warn", "data": {"types": [], "invalid": 0}},
                {"id": "title", "status": "pass", "data": {"length": 50}},
                {"id": "hreflang", "status": "warn", "data": {}},
            ],
            "privacy": [
                {"id": "imprint", "status": "warn", "data": {}},
                {"id": "consent", "status": "warn", "data": {"embedsOnly": True}},
                {"id": "terms", "status": "info", "data": {"shop": False}},
            ],
        }
    }

    def test_legal_and_ranking_problems_carry_the_checked_note(self):
        text, refs = build_input(self.RESULT, "mobile")
        payload = json.loads(text)
        privacy = {e["ref"]: e for e in payload["privacyChecks"]}
        seo = {e["ref"]: e for e in payload["seoChecks"]}

        self.assertEqual(privacy["privacy.imprint"]["risk"], "legal")
        self.assertIn("Ekertv", privacy["privacy.imprint"]["riskNote"])
        self.assertEqual(seo["seo.structuredData"]["risk"], "ranking")
        self.assertIn("not a direct ranking factor", seo["seo.structuredData"]["riskNote"])
        # A hint, an embed-only consent note or an unlisted check: no risk.
        self.assertNotIn("risk", privacy["privacy.terms"])
        self.assertNotIn("risk", privacy["privacy.consent"])
        self.assertNotIn("risk", seo["seo.hreflang"])
        self.assertEqual(refs["privacy.imprint"], "legal")
        self.assertIsNone(refs["seo.hreflang"])

    def test_an_imprint_not_found_is_explained_carefully(self):
        text, _refs = build_input(self.RESULT, "mobile")
        note = {e["ref"]: e for e in json.loads(text)["privacyChecks"]}["privacy.imprint"]["riskNote"]
        self.assertIn("may be somewhere else", note)
        self.assertIn("easily, directly and permanently accessible", note)
        self.assertIn("Ekertv", note)

        # A linked imprint with missing details: only the law, no "not found".
        linked = {"seo": {"privacy": [{"id": "imprint", "status": "warn", "data": {"problem": "missing", "missing": ["taxNumber"]}}]}}
        text, _refs = build_input(linked, "mobile")
        note = json.loads(text)["privacyChecks"][0]["riskNote"]
        self.assertNotIn("may be somewhere else", note)
        self.assertIn("Ekertv", note)

    def test_problems_with_a_risk_come_first_within_their_status(self):
        text, _refs = build_input(self.RESULT, "mobile")
        order = [e["ref"] for e in json.loads(text)["seoChecks"]]
        self.assertEqual(order, ["seo.structuredData", "seo.hreflang"])

    def test_actions_get_the_risk_label_from_the_table_not_the_model(self):
        _text, refs = build_input(self.RESULT, "mobile")
        answer = {
            "summary": "Hiányzik az impresszum.",
            "actions": [
                {"title": "Impresszum", "why": "Bírság.", "effort": "small", "refs": ["privacy.imprint"], "risk": "none"},
                {"title": "Séma", "why": "Kevesebb kattintás.", "effort": "small", "refs": ["seo.structuredData", "privacy.imprint"]},
                {"title": "Séma", "why": "Kevesebb kattintás.", "effort": "small", "refs": ["seo.structuredData"]},
                {"title": "Nyelvek", "why": "x", "effort": "small", "refs": ["seo.hreflang"]},
            ],
        }
        parsed = parse_answer(json.dumps(answer), refs)
        self.assertEqual([a.get("risk") for a in parsed["actions"]], ["legal", "legal", "ranking", None])

    def test_the_prompt_asks_for_fines_and_rankings_without_amounts(self):
        from .ai_summary import SYSTEM_INSTRUCTION

        self.assertIn("riskNote", SYSTEM_INSTRUCTION)
        self.assertIn("Never give amounts", SYSTEM_INSTRUCTION)


class ParseAnswerTests(SimpleTestCase):
    REFS = {"privacy.consent", "seo.title"}

    def test_keeps_how_to_fix_when_given(self):
        answer = {
            "summary": "Első bekezdés.\n\nMásodik bekezdés.",
            "actions": [
                {"title": "A", "why": "a", "how": "Így.", "effort": "small", "refs": ["privacy.consent"]},
                {"title": "B", "why": "b", "effort": "small", "refs": ["seo.title"]},
            ],
        }
        parsed = parse_answer(json.dumps(answer), self.REFS)
        self.assertEqual(parsed["summary"], "Első bekezdés.\n\nMásodik bekezdés.")
        self.assertEqual(parsed["actions"][0]["how"], "Így.")
        self.assertNotIn("how", parsed["actions"][1])

    def test_drops_actions_pointing_at_items_that_were_not_measured(self):
        answer = {
            "summary": "Rendben.",
            "actions": [
                {"title": "A", "why": "a", "effort": "small", "refs": ["privacy.consent"]},
                {"title": "B", "why": "b", "effort": "small", "refs": ["seo.made-up"]},
                {"title": "C", "why": "c", "effort": "small", "refs": ["seo.title", "tech.nope"]},
                {"title": "D", "why": "d", "effort": "small", "refs": []},
                {"title": "E", "why": "e", "effort": "huge", "refs": ["seo.title"]},
            ],
        }
        parsed = parse_answer(json.dumps(answer), self.REFS)

        self.assertEqual([a["title"] for a in parsed["actions"]], ["A"])

    def test_malformed_json_or_empty_summary_gives_no_summary(self):
        for text in ["{nem json", "[]", json.dumps({"summary": "  ", "actions": []})]:
            with self.subTest(text=text), self.assertRaises(GeminiError):
                parse_answer(text, self.REFS)


def models_list(*names):
    """Google's model list answer, for discovery."""
    body = {
        "models": [
            {"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]} for name in names
        ]
    }
    return mock.Mock(ok=True, status_code=200, json=lambda: body)


@override_settings(GEMINI_API_KEY="teszt-kulcs", GEMINI_MODEL="gemini-teszt")
class GeminiClientTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        # No discovered models unless a test says otherwise; never the network.
        patcher = mock.patch("sitecheck.ai_summary.requests.get", return_value=models_list())
        self.models_get = patcher.start()
        self.addCleanup(patcher.stop)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_sends_the_key_schema_and_language(self, post):
        post.return_value = gemini_response(GOOD_ANSWER)

        parsed = summarise(RESULT, "mobile", "de")

        self.assertEqual(len(parsed["actions"]), 3)
        args, kwargs = post.call_args
        self.assertIn("/models/gemini-teszt:generateContent", args[0])
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], "teszt-kulcs")
        self.assertEqual(kwargs["timeout"], 20)
        body = kwargs["json"]
        config = body["generationConfig"]
        self.assertEqual((config["temperature"], config["responseMimeType"]), (0.2, "application/json"))
        self.assertIn("actions", config["responseSchema"]["properties"])
        self.assertIn("German", body["systemInstruction"]["parts"][0]["text"])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_failures_raise(self, post):
        cases = {
            "timeout": requests.Timeout(),
            "quota": gemini_response({}, status_code=429),
            "server": gemini_response({}, status_code=500),
            "cut short": gemini_response('{"summary": "Az old', finish="MAX_TOKENS"),
        }
        for name, outcome in cases.items():
            post.reset_mock(side_effect=True, return_value=True)
            if isinstance(outcome, Exception):
                post.side_effect = outcome
            else:
                post.return_value = outcome
            with self.subTest(name), self.assertRaises(GeminiError):
                summarise(RESULT, "mobile", "hu")

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_silent_attempt_is_tried_once_more(self, post):
        post.side_effect = [requests.Timeout(), gemini_response(GOOD_ANSWER)]

        parsed = summarise(RESULT, "mobile", "hu")

        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(parsed["actions"]), 3)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_gives_up_after_two_silent_attempts(self, post):
        post.side_effect = requests.Timeout()

        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")
        self.assertEqual(post.call_count, 2)

    @override_settings(GEMINI_FALLBACK_MODELS="gemini-tartalek")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_silent_model_hands_over_at_once_and_rests(self, post):
        # A model out of quota may just hang instead of answering 429.
        post.side_effect = [requests.Timeout(), gemini_response(GOOD_ANSWER)]

        summarise(RESULT, "mobile", "hu")

        urls = [call.args[0] for call in post.call_args_list]
        self.assertIn("/models/gemini-teszt:", urls[0])
        self.assertIn("/models/gemini-tartalek:", urls[1])

        # The next request goes straight to the model that answers.
        post.reset_mock(side_effect=True)
        post.side_effect = [gemini_response(GOOD_ANSWER)]
        summarise(RESULT, "mobile", "hu")
        self.assertIn("/models/gemini-tartalek:", post.call_args.args[0])

    @override_settings(GEMINI_FALLBACK_MODELS="gemini-tartalek")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_resting_model_is_still_tried_last(self, post):
        cache.set("gemini-resting:gemini-teszt", 1, 60)
        post.side_effect = [gemini_response({}, status_code=429), gemini_response(GOOD_ANSWER)]

        summarise(RESULT, "mobile", "hu")

        urls = [call.args[0] for call in post.call_args_list]
        self.assertIn("/models/gemini-tartalek:", urls[0])
        self.assertIn("/models/gemini-teszt:", urls[1])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_lite_models_are_tried_first_and_latest_aliases_last(self, post):
        self.models_get.return_value = models_list(
            "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-pro"
        )
        post.return_value = gemini_response({}, status_code=429)

        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")

        urls = [call.args[0].split("/models/")[1].split(":")[0] for call in post.call_args_list]
        self.assertEqual(urls, ["gemini-teszt", "gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.5-flash"])

    @override_settings(GEMINI_FALLBACK_MODELS="gemini-tartalek, gemini-harmadik")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_falls_back_to_the_next_model_when_one_is_out_of_quota(self, post):
        post.side_effect = [gemini_response({}, status_code=429), gemini_response(GOOD_ANSWER)]

        parsed = summarise(RESULT, "mobile", "hu")

        self.assertEqual(len(parsed["actions"]), 3)
        urls = [call.args[0] for call in post.call_args_list]
        self.assertIn("/models/gemini-teszt:", urls[0])
        self.assertIn("/models/gemini-tartalek:", urls[1])

    @override_settings(GEMINI_FALLBACK_MODELS="gemini-tartalek")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_gives_up_when_every_model_is_out_of_quota(self, post):
        post.return_value = gemini_response({}, status_code=429)

        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")
        self.assertEqual(post.call_count, 2)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_finds_a_text_model_by_itself_when_the_configured_one_is_out_of_quota(self, post):
        self.models_get.return_value = models_list(
            "gemini-teszt", "gemini-4-argon", "gemini-3.8-flash-tts", "gemini-nano-banana-2.1", "gemini-4-neon-flash"
        )
        post.side_effect = [gemini_response({}, status_code=429), gemini_response(GOOD_ANSWER)]

        summarise(RESULT, "mobile", "hu")

        urls = [call.args[0] for call in post.call_args_list]
        # Flash first; speech and picture models are never asked.
        self.assertIn("/models/gemini-4-neon-flash:", urls[1])
        # The list is looked up once, then kept.
        post.side_effect = [gemini_response({}, status_code=429), gemini_response(GOOD_ANSWER)]
        summarise(RESULT, "mobile", "hu")
        self.assertEqual(self.models_get.call_count, 1)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_tries_at_most_three_discovered_models(self, post):
        self.models_get.return_value = models_list("gemini-a", "gemini-b", "gemini-c", "gemini-d", "gemini-e")
        post.return_value = gemini_response({}, status_code=429)

        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")
        self.assertEqual(post.call_count, 4)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_asks_again_without_thinking_when_the_model_has_none(self, post):
        refused = gemini_response({}, status_code=400)
        refused.text = "Thinking level is not supported for this model."
        post.side_effect = [refused, gemini_response(GOOD_ANSWER)]

        summarise(RESULT, "mobile", "hu")

        first, second = (call.kwargs["json"]["generationConfig"] for call in post.call_args_list)
        self.assertIn("thinkingConfig", first)
        self.assertNotIn("thinkingConfig", second)

    @override_settings(GEMINI_API_KEY="")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_without_a_key_nothing_is_sent(self, post):
        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")
        post.assert_not_called()


@override_settings(GEMINI_API_KEY="teszt-kulcs")
class ExplainAPITests(APITestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("sitecheck.ai_summary.requests.get", return_value=models_list())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cache_result()

    def cache_result(self, url=SITE, strategy="mobile", lang="hu"):
        cache.set(f"sitecheck:{check_digest(url, strategy, lang)}", RESULT, 60)

    def post(self, payload=None, ip="203.0.113.10"):
        payload = payload or {"url": SITE, "strategy": "mobile", "lang": "hu"}
        return self.client.post(
            URL, payload, format="json", secure=True, HTTP_X_FORWARDED_FOR=ip, REMOTE_ADDR="10.0.0.1"
        )

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_summarises_a_cached_check(self, post):
        post.return_value = gemini_response(GOOD_ANSWER)

        response = self.post()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["summary"], GOOD_ANSWER["summary"])
        self.assertEqual([a["refs"][0] for a in response.data["actions"]], ["privacy.consent", "tech.pageWeight", "seo.title"])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_made_up_refs_are_filtered_out(self, post):
        answer = {**GOOD_ANSWER, "actions": [{**GOOD_ANSWER["actions"][0], "refs": ["privacy.gdprFine"]}]}
        post.return_value = gemini_response(answer)

        response = self.post()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["actions"], [])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_any_gemini_failure_answers_200_without_summary(self, post):
        outcomes = {
            "malformed json": gemini_response("{nem json"),
            "timeout": requests.Timeout(),
            "quota": gemini_response({}, status_code=429),
            "crash": RuntimeError("boom"),
        }
        for name, outcome in outcomes.items():
            cache.clear()
            self.cache_result()
            post.reset_mock(side_effect=True, return_value=True)
            if isinstance(outcome, Exception):
                post.side_effect = outcome
            else:
                post.return_value = outcome
            with self.subTest(name), self.assertLogs("sitecheck.views", "WARNING"):
                response = self.post()
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertEqual(response.data, {"summary": None})

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_silent_attempt_is_tried_once_more(self, post):
        post.side_effect = [requests.Timeout(), gemini_response(GOOD_ANSWER)]

        parsed = summarise(RESULT, "mobile", "hu")

        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(parsed["actions"]), 3)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_gives_up_after_two_silent_attempts(self, post):
        post.side_effect = requests.Timeout()

        with self.assertRaises(GeminiError):
            summarise(RESULT, "mobile", "hu")
        self.assertEqual(post.call_count, 2)

    @override_settings(GEMINI_API_KEY="")
    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_without_a_key_the_summary_is_null_and_gemini_is_not_called(self, post):
        response = self.post()

        self.assertEqual((response.status_code, response.data), (200, {"summary": None}))
        post.assert_not_called()

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_second_request_is_served_from_the_cache(self, post):
        post.return_value = gemini_response(GOOD_ANSWER)

        first = self.post()
        second = self.post()

        post.assert_called_once()
        self.assertEqual(first.data, second.data)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_check_that_is_no_longer_cached_is_expired(self, post):
        response = self.post({"url": "https://masik.hu", "strategy": "mobile", "lang": "hu"})

        self.assertEqual((response.status_code, response.data), (404, {"error": "expired"}))
        post.assert_not_called()

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_while_one_summary_is_written_others_are_told_to_retry(self, post):
        cache.add(f"sitecheck-explain:{check_digest(SITE, 'mobile', 'hu')}:lock", 1, 60)

        response = self.post()

        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        post.assert_not_called()

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_too_many_requests_from_one_visitor_are_refused(self, post):
        from .throttles import SiteCheckExplainThrottle

        post.return_value = gemini_response(GOOD_ANSWER)
        with mock.patch.object(SiteCheckExplainThrottle, "THROTTLE_RATES", {"site_check_explain": "2/min"}):
            codes = [self.post().status_code for _ in range(3)]

        self.assertEqual(codes, [200, 200, status.HTTP_429_TOO_MANY_REQUESTS])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_the_daily_ceiling_applies_to_all_visitors_together(self, post):
        from .throttles import SiteCheckExplainGlobalThrottle

        post.return_value = gemini_response(GOOD_ANSWER)
        rates = {"site_check_explain_global": "1/day"}
        with mock.patch.object(SiteCheckExplainGlobalThrottle, "THROTTLE_RATES", rates):
            first = self.post(ip="203.0.113.1")
            second = self.post(ip="203.0.113.2")

        self.assertEqual((first.status_code, second.status_code), (200, status.HTTP_429_TOO_MANY_REQUESTS))
