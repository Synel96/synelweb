import base64
import json
import sys
import types
from unittest import mock

from django.contrib.auth import get_user_model

from quotes.models import QuoteRequest

from .models import CrmLink, PushKeys, PushSubscription
from .push import keys, notify_new_quote
from .tests import CrmApiTestCase

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"
SUBSCRIPTION = {"endpoint": ENDPOINT, "keys": {"p256dh": "BNcRdreALRFX_key-1", "auth": "tBHItJI5svbpez7KI4CCXg"}}


class FakeWebPushException(Exception):
    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response


def fake_pywebpush():
    """pywebpush stand-in: records the calls instead of reaching a push service."""
    module = types.ModuleType("pywebpush")
    module.WebPushException = FakeWebPushException
    module.webpush = mock.Mock()
    return module


class PushTestCase(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.pywebpush = fake_pywebpush()
        patcher = mock.patch.dict(sys.modules, {"pywebpush": self.pywebpush})
        patcher.start()
        self.addCleanup(patcher.stop)

    def push(self, method, path="/crm-api/push/", body=None):
        return getattr(self.client, method)(
            path,
            data=json.dumps(body) if body is not None else None,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def subscribe(self, user, endpoint=ENDPOINT):
        return PushSubscription.objects.create(user=user, endpoint=endpoint, p256dh="p", auth="a")


class PushKeyTests(PushTestCase):
    def test_key_pair_is_made_once_and_kept(self):
        public, private = keys()
        self.assertEqual(keys(), (public, private))
        self.assertEqual(PushKeys.objects.count(), 1)
        # An uncompressed P-256 point and a 32-byte private key, base64url.
        self.assertEqual(len(base64.urlsafe_b64decode(public + "==")), 65)
        self.assertEqual(len(base64.urlsafe_b64decode(private + "==")), 32)

    def test_only_staff_get_the_public_key(self):
        self.assertEqual(self.client.get("/crm-api/push/").status_code, 401)
        self.sign_in()
        response = self.client.get("/crm-api/push/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"publicKey": keys()[0]})
        self.assertNotIn(keys()[1], response.content.decode())


class PushSubscriptionTests(PushTestCase):
    def test_subscribe_and_unsubscribe_this_device(self):
        self.sign_in()
        response = self.push("post", body={"subscription": SUBSCRIPTION})
        self.assertEqual(response.status_code, 201, response.content)
        sub = PushSubscription.objects.get()
        self.assertEqual((sub.user, sub.endpoint, sub.auth), (self.staff, ENDPOINT, "tBHItJI5svbpez7KI4CCXg"))

        # Subscribing again (e.g. new keys) updates the same device.
        again = {**SUBSCRIPTION, "keys": {"p256dh": "new", "auth": "new"}}
        self.push("post", body={"subscription": again})
        self.assertEqual(PushSubscription.objects.get().p256dh, "new")

        self.assertEqual(self.push("delete", body={"endpoint": ENDPOINT}).status_code, 200)
        self.assertFalse(PushSubscription.objects.exists())

    def test_rejects_what_is_not_a_push_subscription(self):
        self.sign_in()
        for bad in (
            {},
            {"subscription": {"endpoint": "http://insecure.example/x", "keys": SUBSCRIPTION["keys"]}},
            {"subscription": {"endpoint": ENDPOINT}},
            {"subscription": {"endpoint": ENDPOINT, "keys": {"p256dh": "<script>", "auth": "a"}}},
            {"subscription": {"endpoint": "https://x/" + "a" * 1000, "keys": SUBSCRIPTION["keys"]}},
        ):
            self.assertEqual(self.push("post", body=bad).status_code, 400, bad)
        self.assertFalse(PushSubscription.objects.exists())

    def test_cannot_remove_another_users_device(self):
        other = get_user_model().objects.create_user("masik", password="x", is_staff=True)
        self.subscribe(other)
        self.sign_in()
        self.push("delete", body={"endpoint": ENDPOINT})
        self.assertTrue(PushSubscription.objects.exists())

    def test_signed_out_cannot_subscribe(self):
        self.csrf()
        self.assertEqual(self.push("post", body={"subscription": SUBSCRIPTION}).status_code, 401)

    def test_test_notification_goes_to_own_devices_only(self):
        other = get_user_model().objects.create_user("masik", password="x", is_staff=True)
        self.subscribe(other, "https://push.example/other")
        self.subscribe(self.staff)
        self.sign_in()
        response = self.push("post", path="/crm-api/push/test/")
        self.assertEqual(response.json(), {"sent": 1})
        call = self.pywebpush.webpush.call_args
        self.assertEqual(call.kwargs["subscription_info"]["endpoint"], ENDPOINT)
        self.assertEqual(call.kwargs["vapid_private_key"], keys()[1])
        self.assertEqual(json.loads(call.kwargs["data"])["title"], "Próbaértesítés")


class QuotePushTests(PushTestCase):
    def quote(self):
        return QuoteRequest.objects.create(
            mode="simple",
            service="unsure",
            service_name="Syna chatből",
            name="Kiss Anna",
            email="anna@example.hu",
            message="Landing oldal kell a fodrászatomnak.",
            consent=True,
        )

    def test_new_quote_request_is_pushed_to_every_subscribed_staff_user(self):
        self.subscribe(self.staff)
        other = get_user_model().objects.create_user("masik", password="x", is_staff=True)
        self.subscribe(other, "https://push.example/other")
        gone = get_user_model().objects.create_user("regi", password="x", is_staff=True, is_active=False)
        self.subscribe(gone, "https://push.example/inactive")

        with mock.patch("crm.push.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: types.SimpleNamespace(start=target)
            with self.captureOnCommitCallbacks(execute=True):
                quote = self.quote()

        deal_id = CrmLink.objects.get(collection="quote-requests", object_id=quote.pk).record_id
        calls = self.pywebpush.webpush.call_args_list
        self.assertEqual(
            sorted(c.kwargs["subscription_info"]["endpoint"] for c in calls),
            sorted(["https://push.example/other", ENDPOINT]),
        )
        payload = json.loads(calls[0].kwargs["data"])
        self.assertEqual(
            payload,
            {
                "title": "Új ajánlatkérés",
                "body": "Kiss Anna · Syna chatből",
                "url": f"/deals?id={deal_id}",
                "tag": f"quote-{quote.pk}",
            },
        )
        # The e-mail address and the message stay out of the notification.
        self.assertNotIn("anna@example.hu", calls[0].kwargs["data"])

    def test_no_subscriptions_no_push(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.quote()
        self.pywebpush.webpush.assert_not_called()

    def test_expired_devices_are_forgotten_and_the_rest_still_notified(self):
        self.subscribe(self.staff, "https://push.example/expired")
        self.subscribe(self.staff, "https://push.example/broken")
        self.subscribe(self.staff)

        def webpush(subscription_info, **kwargs):
            endpoint = subscription_info["endpoint"]
            if endpoint.endswith("expired"):
                raise FakeWebPushException("gone", response=types.SimpleNamespace(status_code=410))
            if endpoint.endswith("broken"):
                raise FakeWebPushException("server error", response=types.SimpleNamespace(status_code=500))

        self.pywebpush.webpush.side_effect = webpush
        quote = self.quote()
        self.assertTrue(notify_new_quote(quote, "deal1", run_async=False))
        self.assertEqual(self.pywebpush.webpush.call_count, 3)
        self.assertEqual(
            sorted(PushSubscription.objects.values_list("endpoint", flat=True)),
            sorted(["https://push.example/broken", ENDPOINT]),
        )
