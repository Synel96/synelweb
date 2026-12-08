import json
from copy import deepcopy
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from .ai_summary import GeminiError
from .compare import build_input, parse_answer, verdict
from .test_ai_summary import RESULT, gemini_response, models_list
from .views import check_digest

URL = "/api/site-check/compare/"
OWN = "https://pelda.hu"
RIVAL = "https://konkurens.hu"

STRONG = deepcopy(RESULT)
STRONG["scores"] = {"performance": 98, "accessibility": 100, "bestPractices": 100, "seo": 100}
STRONG["tech"] = [{"id": "pageWeight", "status": "pass", "data": {"kb": 600, "requests": 20}}]
STRONG["seo"]["checks"] = [{"id": "title", "status": "pass", "data": {"length": 48}}]
STRONG["seo"]["privacy"] = [{"id": "consent", "status": "pass", "data": {}}]

ANSWER = {
    "summary": "A te oldalad technikailag jobb állapotban van.\n\nA konkurens oldala lassabb.",
    "ownStrengths": [{"title": "Gyorsabb betöltés", "detail": "1,2 s vs 4,1 s."}],
    "competitorStrengths": [{"title": "", "detail": "üres cím, eldobjuk"}],
}


class VerdictTests(SimpleTestCase):
    def test_the_higher_average_score_wins(self):
        self.assertEqual(verdict(STRONG, RESULT), "own")
        self.assertEqual(verdict(RESULT, STRONG), "competitor")

    def test_close_scores_are_decided_by_the_problems_found(self):
        fewer = deepcopy(RESULT)
        fewer["tech"] = [{"id": "pageWeight", "status": "pass", "data": {}}]
        fewer["scores"] = {**RESULT["scores"], "performance": RESULT["scores"]["performance"] - 2}
        self.assertEqual(verdict(fewer, RESULT), "own")
        self.assertEqual(verdict(RESULT, deepcopy(RESULT)), "even")

    def test_the_input_has_both_sites_and_the_outcome_but_no_address(self):
        text, outcome = build_input(STRONG, RESULT, "mobile")
        payload = json.loads(text)
        self.assertEqual(outcome, "own")
        self.assertEqual(payload["outcome"]["better"], "own")
        self.assertEqual(payload["outcome"]["competitor"]["fails"], 2)
        self.assertEqual(payload["ownSite"]["scores"][0]["value"], 98)
        self.assertEqual(payload["competitorSite"]["scores"][0]["value"], 48)
        self.assertNotIn("pelda.hu", text)


class ParseTests(SimpleTestCase):
    def test_keeps_the_server_verdict_and_drops_empty_points(self):
        parsed = parse_answer(json.dumps({**ANSWER, "verdict": "competitor"}), "own")
        self.assertEqual(parsed["verdict"], "own")
        self.assertEqual(len(parsed["ownStrengths"]), 1)
        self.assertEqual(parsed["competitorStrengths"], [])

    def test_unusable_answers_raise(self):
        for text in ("nem json", json.dumps({"summary": " "}), json.dumps([1])):
            with self.assertRaises(GeminiError):
                parse_answer(text, "even")


@override_settings(GEMINI_API_KEY="teszt-kulcs", GEMINI_MODEL="gemini-teszt")
class CompareAPITests(APITestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("sitecheck.ai_summary.requests.get", return_value=models_list())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _cache(self, url, result):
        cache.set(f"sitecheck:{check_digest(url, 'mobile', 'hu')}", result, 60)

    def _post(self, **extra):
        payload = {"url": OWN, "competitor": RIVAL, "strategy": "mobile", **extra}
        return self.client.post(URL, payload, format="json", secure=True)

    def test_needs_both_checks_in_the_cache(self):
        self._cache(OWN, STRONG)
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, {"error": "expired"})

    def test_the_same_site_twice_is_refused(self):
        response = self._post(competitor="pelda.hu/")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_compares_and_caches(self, post):
        self._cache(OWN, STRONG)
        self._cache(RIVAL, RESULT)
        post.return_value = gemini_response(ANSWER)

        first = self._post()
        second = self._post()

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["verdict"], "own")
        self.assertEqual(first.data["ownStrengths"][0]["title"], "Gyorsabb betöltés")
        self.assertEqual(second.data, first.data)
        self.assertEqual(post.call_count, 1)
        body = post.call_args.kwargs["json"]
        self.assertIn("competitorStrengths", body["generationConfig"]["responseSchema"]["properties"])
        self.assertIn("Hungarian", body["systemInstruction"]["parts"][0]["text"])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_failure_is_no_comparison_not_an_error(self, post):
        self._cache(OWN, STRONG)
        self._cache(RIVAL, RESULT)
        post.return_value = gemini_response("nem json")
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"summary": None})

    @override_settings(GEMINI_API_KEY="")
    def test_without_a_key_there_is_no_comparison(self):
        self._cache(OWN, STRONG)
        self._cache(RIVAL, RESULT)
        self.assertEqual(self._post().data, {"summary": None})
