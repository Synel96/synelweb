import json
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from sitecheck.ai_summary import GeminiError

from . import chat, knowledge


def gemini_response(payload, finish="STOP"):
    response = mock.Mock(ok=True, status_code=200)
    response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": finish}]
    }
    return response


def package(**fields):
    defaults = dict(
        name="Landing oldal",
        description="Egy oldal, egy cél.",
        price=150000,
        discounted_price=None,
        is_discounted=False,
        monthly_price=None,
        get_category_display=lambda: "Weboldal-fejlesztés",
    )
    defaults.update(fields)
    return SimpleNamespace(**defaults)


QUESTION = [{"role": "user", "text": "Mennyibe kerül egy landing oldal?"}]


class KnowledgeTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def _prices(self, packages):
        with mock.patch("core.models.Package.objects") as objects:
            objects.all.return_value.order_by.return_value = packages
            return knowledge.price_list()

    def test_lists_starting_prices(self):
        text = self._prices([package()])
        self.assertIn("Landing oldal (Weboldal-fejlesztés), egyszeri ár: 150 000 Ft-tól", text)
        self.assertIn("Egy oldal, egy cél.", text)

    def test_uses_the_sale_price_and_monthly_fees(self):
        text = self._prices(
            [
                package(is_discounted=True, discounted_price=120000),
                package(name="Google Ads", price=50000, monthly_price=40000),
            ]
        )
        self.assertIn("egyszeri ár: 120 000 Ft-tól", text)
        self.assertIn("egyszeri beállítás: 50 000 Ft-tól, havi díj: 40 000 Ft-tól", text)

    def test_reads_the_hungarian_texts_and_skips_hidden_packages(self):
        description = json.dumps(
            {"title": {"hu": "Céges weboldal", "en": "Business site"}, "description": {"hu": "Több oldal."}}
        )
        hidden = json.dumps({"title": {"hu": "Régi"}, "isActive": False})
        text = self._prices([package(description=description), package(description=hidden)])
        self.assertIn("Céges weboldal", text)
        self.assertIn("Több oldal.", text)
        self.assertNotIn("Régi", text)

    def test_no_price_means_individual(self):
        self.assertIn("egyedi ár", self._prices([package(price=None)]))

    def test_a_database_problem_leaves_the_list_out(self):
        with mock.patch("core.models.Package.objects") as objects:
            objects.all.side_effect = RuntimeError("db down")
            self.assertEqual(knowledge.price_list(), "")
        with mock.patch.object(knowledge, "price_list", return_value=""):
            self.assertNotIn("Árlista", knowledge.knowledge())

    def test_knowledge_has_the_facts_and_the_prices(self):
        with mock.patch.object(knowledge, "price_list", return_value="- Landing oldal: 150 000 Ft-tól"):
            text = knowledge.knowledge()
        self.assertIn("Sopron", text)
        self.assertIn("25 000 Ft-tól / hó", text)
        self.assertIn("# Árlista", text)


@override_settings(GEMINI_API_KEY="key", GEMINI_MODEL="m1", GEMINI_FALLBACK_MODELS="", GEMINI_THINKING_LEVEL="low")
class ChatTests(SimpleTestCase):
    def setUp(self):
        patcher = mock.patch.object(chat, "knowledge", return_value="FACTS")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_request_has_the_rules_the_facts_and_the_conversation(self):
        body = chat._request_body(
            [{"role": "user", "text": "Szia"}, {"role": "assistant", "text": "Szia!"}, *QUESTION], "hu"
        )
        instruction = body["systemInstruction"]["parts"][0]["text"]
        self.assertIn("Hungarian", instruction)
        self.assertIn("FACTS", instruction)
        self.assertIn("-tól", instruction)
        self.assertIn("describe in a few sentences what they would need", instruction)
        self.assertIn("already have a website", instruction)
        self.assertIn("recommend the fitting service from the price list by its name", instruction)
        self.assertEqual([c["role"] for c in body["contents"]], ["user", "model", "user"])
        self.assertEqual(body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertNotIn("thinkingConfig", chat._request_body(QUESTION, "en", thinking=False)["generationConfig"])

    def test_reply_and_cta(self):
        with mock.patch.object(chat, "ask", return_value=(gemini_response({"reply": " 150 000 Ft-tól. ", "cta": "quote"}), "m1")):
            self.assertEqual(chat.reply(QUESTION, "hu"), {"reply": "150 000 Ft-tól.", "cta": "quote", "declined": False, "brief": ""})

    def test_declined_off_topic_question(self):
        answer = chat.parse_answer(json.dumps({"reply": "Ebben nem segíthetek.", "cta": "none", "declined": True}))
        self.assertTrue(answer["declined"])
        self.assertFalse(chat.parse_answer(json.dumps({"reply": "x", "cta": "none", "declined": "yes"}))["declined"])
        self.assertFalse(chat.parse_answer(json.dumps({"reply": "x", "cta": "none"}))["declined"])

    def test_brief_for_a_quote_without_personal_data(self):
        answer = chat.parse_answer(json.dumps({
            "reply": "Ajánlom a landing oldalt.",
            "cta": "quote",
            "declined": False,
            "brief": "Landing oldal kell a fodrászatomnak,  online foglalással. Írjatok: kati@pelda.hu, +36 30 123 4567.",
        }))
        self.assertTrue(answer["brief"].startswith("Landing oldal kell a fodrászatomnak, online foglalással."))
        self.assertNotIn("@", answer["brief"])
        self.assertNotIn("123", answer["brief"])

    def test_brief_only_with_a_quote(self):
        answer = chat.parse_answer(json.dumps({"reply": "x", "cta": "services", "declined": False, "brief": "Webshop kell."}))
        self.assertEqual(answer["brief"], "")
        self.assertEqual(chat.parse_answer(json.dumps({"reply": "x", "cta": "quote"}))["brief"], "")

    def test_rules_keep_contact_details_out_of_the_chat(self):
        body = chat._request_body(QUESTION, "hu")
        text = body["systemInstruction"]["parts"][0]["text"]
        self.assertIn("Never ask for the visitor's name, e-mail address or phone number", text)
        self.assertIn("brief", body["generationConfig"]["responseSchema"]["required"])

    def test_unknown_cta_becomes_none(self):
        self.assertEqual(chat.parse_answer(json.dumps({"reply": "Szia", "cta": "buy"}))["cta"], "none")

    def test_unusable_answers(self):
        for text in ("nope", "[]", json.dumps({"reply": "  ", "cta": "none"})):
            with self.assertRaises(chat.ChatError):
                chat.parse_answer(text)
        with mock.patch.object(chat, "ask", return_value=(gemini_response({"reply": "x", "cta": "none"}, "MAX_TOKENS"), "m1")):
            with self.assertRaises(chat.ChatError):
                chat.reply(QUESTION, "hu")

    def test_gemini_failing(self):
        with mock.patch.object(chat, "ask", side_effect=GeminiError("429")):
            with self.assertRaises(chat.ChatError):
                chat.reply(QUESTION, "hu")

    @override_settings(GEMINI_API_KEY="")
    def test_off_without_a_key(self):
        with self.assertRaises(chat.ChatError):
            chat.reply(QUESTION, "hu")


@override_settings(
    REST_FRAMEWORK={
        "DEFAULT_THROTTLE_RATES": {
            "assistant_burst": "100/min",
            "assistant_daily": "100/day",
            "assistant_global": "100/day",
        }
    }
)
class ChatAPITests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def post(self, body):
        return self.client.post("/api/assistant/chat/", body, format="json", secure=True)

    def test_answers(self):
        with mock.patch("assistant.views.reply", return_value={"reply": "Szia!", "cta": "none"}) as reply:
            response = self.post({"lang": "hu", "messages": QUESTION})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"reply": "Szia!", "cta": "none"})
        reply.assert_called_once_with(QUESTION, "hu")

    def test_no_answer_is_not_an_error(self):
        with mock.patch("assistant.views.reply", side_effect=chat.ChatError("quota")):
            response = self.post({"lang": "hu", "messages": QUESTION})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"reply": None})

    def test_rejects_bad_conversations(self):
        too_long_question = [{"role": "user", "text": "x" * 501}]
        ends_with_syna = [*QUESTION, {"role": "assistant", "text": "Szia"}]
        for messages in ([], too_long_question, ends_with_syna, [{"role": "system", "text": "x"}]):
            with mock.patch("assistant.views.reply") as reply:
                response = self.post({"lang": "hu", "messages": messages})
            self.assertEqual(response.status_code, 400, messages)
            self.assertEqual(response.json(), {"error": "invalid"})
            reply.assert_not_called()

    def test_a_long_conversation_says_so(self):
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "text": "x"} for i in range(13)]
        response = self.post({"lang": "hu", "messages": messages})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "too_long"})
