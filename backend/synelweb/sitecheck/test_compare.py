import json
from copy import deepcopy
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from .ai_summary import GeminiError
from .compare import build_input, parse_answer, scorecard, verdict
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

    def test_every_area_is_scored_and_weighted(self):
        card = scorecard(STRONG, RESULT)
        rival = card["standing"]["competitor"]
        # Lighthouse 80.5, SEO warn+pass, privacy fail+pass, tech fail+pass,
        # real users "average".
        self.assertEqual(
            rival["areas"],
            {"lighthouse": 80.5, "seo": 75.0, "privacy": 50.0, "tech": 50.0, "realUsers": 50.0},
        )
        self.assertEqual(rival["total"], round((80.5 * 50 + 75 * 15 + 50 * 15 + 50 * 10 + 50 * 10) / 100, 1))
        self.assertEqual((rival["fails"], rival["warnings"]), (2, 1))
        self.assertEqual(card["compared"], ["lighthouse", "seo", "privacy", "tech", "realUsers"])

    def test_the_other_measurements_can_outweigh_the_lighthouse_scores(self):
        # Better Lighthouse scores, but no consent banner, no privacy notice,
        # weak SEO basics and a heavy page.
        fast_but_careless = deepcopy(STRONG)
        fast_but_careless["scores"] = {**RESULT["scores"], "performance": 60}
        fast_but_careless["seo"]["checks"] = [{"id": "title", "status": "fail", "data": {}}]
        fast_but_careless["seo"]["privacy"] = [
            {"id": "consent", "status": "fail", "data": {}},
            {"id": "privacyPolicy", "status": "fail", "data": {}},
        ]
        fast_but_careless["tech"] = [{"id": "pageWeight", "status": "fail", "data": {}}]
        self.assertGreater(
            scorecard(fast_but_careless, RESULT)["standing"]["own"]["areas"]["lighthouse"],
            scorecard(fast_but_careless, RESULT)["standing"]["competitor"]["areas"]["lighthouse"],
        )
        self.assertEqual(verdict(fast_but_careless, RESULT), "competitor")

    def test_an_area_missing_on_one_side_is_left_out_for_both(self):
        no_field = deepcopy(STRONG)
        no_field["field"] = []
        card = scorecard(no_field, RESULT)
        self.assertNotIn("realUsers", card["compared"])
        self.assertIsNone(card["standing"]["own"]["areas"]["realUsers"])
        self.assertEqual(card["standing"]["competitor"]["areas"]["realUsers"], 50.0)

    def test_close_totals_are_decided_by_the_problems_found(self):
        fewer = deepcopy(RESULT)
        fewer["tech"].append({"id": "fonts", "status": "pass", "data": {}})
        fewer["tech"][0]["status"] = "warn"
        fewer["scores"] = {**RESULT["scores"], "performance": RESULT["scores"]["performance"] - 20}
        a, b = scorecard(fewer, RESULT)["standing"].values()
        self.assertLess(abs(a["total"] - b["total"]), 3)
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
        self.assertGreater(first.data["standing"]["own"]["total"], first.data["standing"]["competitor"]["total"])
        self.assertEqual(first.data["ownStrengths"][0]["title"], "Gyorsabb betöltés")
        self.assertEqual(second.data, first.data)
        self.assertEqual(post.call_count, 1)
        body = post.call_args.kwargs["json"]
        self.assertIn("competitorStrengths", body["generationConfig"]["responseSchema"]["properties"])
        # Room for the longer answer and the model's thinking.
        self.assertGreaterEqual(body["generationConfig"]["maxOutputTokens"], 8192)
        self.assertIn("Hungarian", body["systemInstruction"]["parts"][0]["text"])

    @mock.patch("sitecheck.ai_summary.requests.post")
    def test_a_failure_is_no_comparison_not_an_error(self, post):
        self._cache(OWN, STRONG)
        self._cache(RIVAL, RESULT)
        post.return_value = gemini_response("nem json")
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["summary"])
        # The measured verdict is there all the same.
        self.assertEqual(response.data["verdict"], "own")
        self.assertIn("total", response.data["standing"]["own"])

    @override_settings(GEMINI_API_KEY="")
    def test_without_a_key_there_is_no_text_but_a_verdict(self):
        self._cache(OWN, STRONG)
        self._cache(RIVAL, RESULT)
        data = self._post().data
        self.assertIsNone(data["summary"])
        self.assertEqual(data["verdict"], "own")
        self.assertEqual(data["standing"]["competitor"]["fails"], 2)
