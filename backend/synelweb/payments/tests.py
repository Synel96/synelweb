import json
import time
from datetime import timedelta
from unittest import mock

import stripe
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from . import sources
from .models import Payment

SETTINGS = {
    "STRIPE_SECRET_KEY": "sk_test_x",
    "STRIPE_WEBHOOK_SECRET": "whsec_x",
    "SYNELWEB_PAYMENT_PAGE": "https://synelweb.hu/fizetes",
    "MERENGO_CARD_PAYMENT": True,
    "QUOTE_NOTIFY_EMAIL": "mi@pelda.hu",
    "EMAIL_HOST": "smtp.example",
}


class FakeSessions:
    """Stripe's side: remembers the pages opened."""

    def __init__(self):
        self.all = {}

    def create(self, params):
        name = f"cs_{len(self.all) + 1}"
        self.all[name] = mock.Mock(id=name, url=f"https://checkout.stripe.com/{name}", status="open", params=params)
        return self.all[name]

    def retrieve(self, name):
        return self.all[name]

    def expire(self, name):
        if self.all[name].status != "open":
            raise stripe.InvalidRequestError("over", None)
        self.all[name].status = "expired"


class StripeMixin:
    """For the tests of anything that is paid by card."""

    def fake_stripe(self):
        cache.clear()
        self.sessions = FakeSessions()
        patches = [
            mock.patch("payments.checkout.sessions", return_value=self.sessions),
            # At once and in the same thread, where the test sees what it did.
            mock.patch("payments.sources.after_commit", side_effect=lambda call, *args: call(*args)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def checkout(self, payment):
        return self.client.post(f"/api/payments/{payment.public_id}/checkout/", secure=True)

    def state(self, payment):
        return self.client.get(f"/api/payments/{payment.public_id}/", secure=True).json()["state"]

    def webhook(self, payment, secret="whsec_x", at=None, **changes):
        session = {
            "id": payment.session_id or "cs_1",
            "payment_status": "paid",
            "payment_intent": "pi_1",
            "metadata": {"payment": str(payment.public_id)},
            **changes,
        }
        body = json.dumps(
            {"type": "checkout.session.completed", "livemode": True, "data": {"object": session}}
        )
        at = at or int(time.time())
        signature = stripe.WebhookSignature._compute_signature(f"{at}.{body}", secret)
        return self.client.post(
            "/api/payments/webhook/",
            body,
            content_type="application/json",
            secure=True,
            HTTP_STRIPE_SIGNATURE=f"t={at},v1={signature}",
        )


@override_settings(**SETTINGS)
class PaymentTests(StripeMixin, TestCase):
    def setUp(self):
        self.fake_stripe()
        self.payment = Payment.objects.create(
            title="Weboldal", amount=150_000, customer_name="Teszt Elek", customer_email="teszt@pelda.hu"
        )

    def test_stripe_knows_all_we_send(self):
        """New versions of its package drop fields, and Stripe refuses those it does not know."""
        self.checkout(self.payment)
        params = self.sessions.all["cs_1"].params
        item = params["line_items"][0]
        known = stripe.params.checkout
        for sent, kind in (
            (params, known.SessionCreateParams),
            (item, known.SessionCreateParamsLineItem),
            (item["price_data"], known.SessionCreateParamsLineItemPriceData),
            (item["price_data"]["product_data"], known.SessionCreateParamsLineItemPriceDataProductData),
            (params["payment_intent_data"], known.SessionCreateParamsPaymentIntentData),
        ):
            with self.subTest(kind=kind.__name__):
                self.assertLessEqual(set(sent), set(kind.__annotations__))

    def test_what_the_page_shows(self):
        data = self.client.get(f"/api/payments/{self.payment.public_id}/", secure=True).json()
        self.assertEqual((data["title"], data["amount"], data["state"]), ("Weboldal", 150_000, "open"))
        self.assertTrue(data["test"])
        self.assertNotIn("teszt@", str(data))

    def test_opens_the_page_of_stripe(self):
        self.assertEqual(self.checkout(self.payment).json(), {"url": "https://checkout.stripe.com/cs_1"})
        params = self.sessions.all["cs_1"].params
        price = params["line_items"][0]["price_data"]
        self.assertEqual((price["currency"], price["unit_amount"]), ("huf", 15_000_000))
        self.assertEqual(params["customer_email"], "teszt@pelda.hu")
        self.assertEqual(
            params["success_url"], f"https://synelweb.hu/fizetes?id={self.payment.public_id}&fizetve=1"
        )
        self.assertTrue(30 * 60 < params["expires_at"] - time.time() < 24 * 3600)

    def test_only_one_page_can_be_paid_at_a_time(self):
        first = self.checkout(self.payment).json()
        self.assertEqual(self.checkout(self.payment).json(), first)
        self.sessions.all["cs_1"].status = "expired"
        self.assertNotEqual(self.checkout(self.payment).json(), first)
        self.sessions.all["cs_2"].status = "complete"
        self.assertEqual(self.checkout(self.payment).status_code, 409)
        self.assertEqual(len(self.sessions.all), 2)

    def test_paid_once_however_often_stripe_says_it(self):
        self.checkout(self.payment)
        for _ in range(2):
            self.assertEqual(self.webhook(self.payment).status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.intent_id), ("paid", "pi_1"))
        self.assertTrue(self.payment.live)
        [letter] = mail.outbox
        self.assertIn("150\u00a0000 Ft", letter.body)
        self.assertEqual(self.state(self.payment), "paid")
        self.assertEqual(self.checkout(self.payment).status_code, 409)

    def test_only_stripe_can_say_it_is_paid(self):
        self.assertEqual(self.webhook(self.payment, secret="whsec_mas").status_code, 400)
        self.assertEqual(self.webhook(self.payment, at=int(time.time()) - 3600).status_code, 400)
        response = self.client.post(
            "/api/payments/webhook/", b"\xff", content_type="application/json", secure=True
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.webhook(self.payment, payment_status="unpaid").status_code, 200)
        self.assertEqual(self.webhook(self.payment, metadata={}).status_code, 200)
        self.assertEqual(self.state(self.payment), "open")

    def test_a_failure_is_left_for_stripe_to_try_again(self):
        self.client.raise_request_exception = False
        with mock.patch.object(sources.SynelwebSource, "received", side_effect=ValueError):
            self.assertEqual(self.webhook(self.payment).status_code, 500)
        self.assertEqual(self.state(self.payment), "open")
        self.assertEqual(self.webhook(self.payment).status_code, 200)
        self.assertEqual(self.state(self.payment), "paid")

    def test_too_late(self):
        self.payment.expires_at = timezone.now() - timedelta(minutes=1)
        self.payment.save()
        self.assertEqual(self.state(self.payment), "closed")
        self.assertEqual(self.checkout(self.payment).status_code, 409)

    def test_closed_without_the_settings(self):
        for name in ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "SYNELWEB_PAYMENT_PAGE"):
            with self.subTest(name), override_settings(**{name: ""}):
                self.assertEqual(self.checkout(self.payment).status_code, 503)
        with override_settings(STRIPE_WEBHOOK_SECRET=""):
            self.assertEqual(self.webhook(self.payment, secret="").status_code, 503)

    def test_stripe_down(self):
        with (
            mock.patch.object(self.sessions, "create", side_effect=stripe.APIConnectionError("x")),
            self.assertLogs("payments.views", "ERROR"),
        ):
            self.assertEqual(self.checkout(self.payment).status_code, 503)
        self.assertEqual(self.checkout(self.payment).status_code, 200)

    def test_admin(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="x"))
        url = "/admin/payments/payment/"
        form = {"title": "Karbantartás", "amount": 100, "description": "", "customer_name": "", "customer_email": ""}
        form |= {"expires_at_0": "", "expires_at_1": ""}
        self.assertEqual(self.client.post(url + "add/", form, secure=True).status_code, 200)  # too little
        self.assertEqual(self.client.post(url + "add/", {**form, "amount": 20_000}, secure=True).status_code, 302)
        made = Payment.objects.get(title="Karbantartás")
        self.assertContains(self.client.get(f"{url}{made.pk}/change/", secure=True), f"fizetes?id={made.public_id}")
        self.checkout(made)
        self.client.post(url, {"action": "withdraw", "_selected_action": [made.pk]}, secure=True)
        self.assertEqual(self.state(made), "closed")
        self.assertEqual(self.sessions.all["cs_1"].status, "expired")


class SdkTests(TestCase):
    @override_settings(**SETTINGS)
    def test_the_client_has_what_is_used(self):
        """The other tests replace the client; this one builds the real one, without calling it."""
        from .checkout import sessions

        for name in ("create", "retrieve", "expire"):
            self.assertTrue(callable(getattr(sessions(), name)))
