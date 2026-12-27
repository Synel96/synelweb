from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from merengo.emails import BUDAPEST, day
from merengo.models import Order, OrderFile, years_after
from payments.models import Payment
from payments.tests import SETTINGS as PAYMENT_SETTINGS
from payments.tests import StripeMixin

from .models import AuditEntry, CrmLink, CrmProfile, CrmRecord
from .tests import CrmApiTestCase

COLLECTION = "addon:merengo:orders"


def cloud(status=200, headers=None):
    response = mock.Mock(status_code=status, headers=headers or {"Content-Length": "4"})
    response.iter_content.return_value = iter([b"kep!"])
    return response


@override_settings(CLOUDINARY_STORAGE={"CLOUD_NAME": "c", "API_KEY": "k", "API_SECRET": "titok"})
class MerengoTestCase(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.order, _ = Order.start()
        self.order.name, self.order.occasion, self.order.scene = "Teszt Elek", "valentin", "egyedi"
        self.order.places = [{"title": "Capri", "story": "Itt kezdődött.", "music": "pachelbel-kanon"}] * 3
        self.order.figures = [{"kind": "pet", "name": "Bodri", "about": "Fehér mancsok."}] * 2
        self.order.status, self.order.submitted_at = "new", timezone.now()
        self.order.save()
        self.photo, self.song = (
            OrderFile.objects.create(order=self.order, kind=kind, cloud_id=f"merengo/a/{kind}", name=kind, place=1)
            for kind in ("place", "audio")
        )
        CrmLink.objects.create(collection="merengo-orders", record_id="deal1", object_id=self.order.pk)
        self.draft, _ = Order.start()


@override_settings(CLOUDINARY_STORAGE={"CLOUD_NAME": "c", "API_KEY": "k", "API_SECRET": "titok"})
class MerengoTests(MerengoTestCase):
    def path(self, file, what):
        return f"/crm-api/merengo/files/{file.pk}/{what}/"

    def post(self, path):
        return self.client.post(path, HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)

    def test_orders_are_listed_without_drafts(self):
        self.sign_in()
        [record] = self.load()[COLLECTION]
        self.assertEqual((record["id"], record["dealId"]), (f"mo-{self.order.pk}", "deal1"))
        self.assertEqual(record["extras"], ["egyedi fő helyszín", "1 helyszín", "1 kisállat"])
        self.assertEqual([file["place"] for file in record["files"]], [1, 1])
        self.assertEqual((record["sceneMusic"], record["places"][0]["music"]), ("", "Pachelbel: Kánon"))
        self.assertNotIn("cloud", str(record))

    def test_only_the_status_can_be_changed(self):
        self.sign_in()
        [record] = self.load()[COLLECTION]
        [result] = self.upsert(COLLECTION, {**record, "status": "delivered", "name": "Más"})
        self.assertTrue(result["ok"], result)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.name), ("delivered", "Teszt Elek"))
        self.assertIsNotNone(self.order.finished_at)
        self.assertIn("status", AuditEntry.objects.get(collection=COLLECTION).fields)
        self.assertFalse(self.upsert(COLLECTION, {**record, "status": "draft"})[0]["ok"])
        self.assertFalse(self.upsert(COLLECTION, {**record, "id": "mo-uj"})[0]["ok"])
        self.assertFalse(self.sync({"op": "delete", "collection": COLLECTION, "id": record["id"]})[0]["ok"])
        self.assertEqual(Order.objects.count(), 2)

    def test_files_open_only_for_those_who_may_see_orders(self):
        preview = self.path(self.photo, "preview")
        self.assertEqual(self.client.get(preview).status_code, 401)
        editor = get_user_model().objects.create_user("szerk", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk")
        self.assertEqual(self.client.get(preview).status_code, 403)
        self.assertEqual(self.post(self.path(self.photo, "link")).status_code, 403)
        self.assertNotIn(COLLECTION, self.load())

    def test_link_to_the_original(self):
        self.sign_in()
        url = self.post(self.path(self.photo, "link")).json()["url"]
        self.assertIn("expires_at=", url)
        self.assertNotIn("titok", url)

    def test_preview_of_a_photo(self):
        self.sign_in()
        with mock.patch("merengo.storage.requests.get", return_value=cloud()) as get:
            response = self.client.get(self.path(self.photo, "preview"), HTTP_ACCEPT="image/avif,image/webp")
            self.assertEqual(b"".join(response.streaming_content), b"kep!")
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/jpeg"))
        self.assertIn("private", response["Cache-Control"])
        url = get.call_args.args[0]
        self.assertTrue(url.startswith("https://res.cloudinary.com/c/image/authenticated/s--"), url)
        self.assertTrue(url.endswith("merengo/a/place.jpg"), url)

    def test_song_can_be_sought(self):
        self.sign_in()
        answer = cloud(206, {"Content-Range": "bytes 0-3/9", "Set-Cookie": "x"})
        with mock.patch("merengo.storage.requests.get", return_value=answer) as get:
            response = self.client.get(self.path(self.song, "preview"), HTTP_RANGE="bytes=0-3")
        self.assertEqual(get.call_args.kwargs["headers"], {"Range": "bytes=0-3"})
        self.assertEqual((response.status_code, response["Content-Range"]), (206, "bytes 0-3/9"))
        self.assertEqual(response["Content-Type"], "audio/mpeg")
        self.assertNotIn("Set-Cookie", response)

    def test_preview_that_cannot_be_opened(self):
        self.sign_in()
        for outcome in ({"return_value": cloud(404)}, {"side_effect": requests.ConnectionError}):
            with mock.patch("merengo.storage.requests.get", **outcome), self.assertLogs("merengo.crm", "ERROR"):
                self.assertEqual(self.client.get(self.path(self.photo, "preview")).status_code, 502)


MAIL = {
    "EMAIL_HOST": "smtp.example",
    "MERENGO_EMAIL_USER": "noreply@pelda.hu",
    "MERENGO_EMAIL_PASSWORD": "x",
    "MERENGO_BANK_ACCOUNT": "11111111-22222222-33333333",
}


@override_settings(**MAIL)
class OfferTests(MerengoTestCase):
    def setUp(self):
        super().setUp()
        self.order.email = "teszt@pelda.hu"
        self.order.billing = {
            "name": "Teszt <Kft.>",
            "taxNumber": "12345678-1-08",
            "country": "Magyarország",
            "zip": "9400",
            "city": "Sopron",
            "address": "Fő tér 1.",
        }
        self.order.early_start = True
        self.order.save()
        CrmRecord.objects.create(collection="deals", record_id="deal1", data={"id": "deal1", "value": 1})
        terms = mock.patch("merengo.emails.requests.get", return_value=mock.Mock(content=b"%PDF"))
        self.terms = terms.start()
        self.addCleanup(terms.stop)

    def act(self, what, **body):
        return self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/{what}/",
            body,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def offer(self, **changes):
        return self.act("offer", **{"price": 21_500, "days": 5, "note": "Szép képek!", **changes})

    def test_offer_then_payment(self):
        self.sign_in()
        response = self.offer()
        self.assertEqual(response.status_code, 200, response.content)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.final_price), ("awaiting", 21_500))
        [letter] = mail.outbox
        self.assertEqual(letter.to, ["teszt@pelda.hu"])
        for text in (letter.body, letter.alternatives[0][0]):
            for part in (
                "21\u00a0500 Ft",
                "a fizetés beérkezése után 5 munkanapon belül",
                MAIL["MERENGO_BANK_ACCOUNT"],
                self.order.number,
                "Szép képek!",
                "12345678-1-08",
                "fizetési kötelezettséggel jár",
                "14 napos elállási határidő lejárta előtt",
            ):
                self.assertIn(part, text)
        self.assertIn("Teszt &lt;Kft.&gt;", letter.alternatives[0][0])
        self.assertEqual(CrmRecord.objects.get(record_id="deal1").data["value"], 21_500)

        self.assertEqual(self.act("paid").json(), {"sent": True})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        self.assertIsNotNone(self.order.paid_at)
        self.assertEqual(mail.outbox[1].attachments[0][0], "merengo-aszf.pdf")
        self.assertEqual(CrmRecord.objects.filter(collection="activities").count(), 2)
        self.assertEqual(self.offer().status_code, 409)  # already paid

    def test_payment_is_noted_even_if_the_letter_fails(self):
        self.sign_in()
        self.offer()
        self.terms.side_effect = requests.ConnectionError
        with self.assertLogs("merengo.offers", "ERROR"):
            self.assertEqual(self.act("paid").json(), {"sent": False})
        self.terms.side_effect = None
        self.assertEqual(self.act("paid").json(), {"sent": True})

    def test_nothing_changes_without_the_letter(self):
        self.sign_in()
        self.assertEqual(self.offer(price=0).status_code, 400)
        self.assertEqual(self.act("paid").status_code, 409)
        with override_settings(MERENGO_BANK_ACCOUNT=""):
            self.assertIn("számlaszám", self.offer().json()["detail"])
        with (
            mock.patch("merengo.emails._send", side_effect=OSError),
            self.assertLogs("merengo.offers", "ERROR"),
        ):
            self.assertEqual(self.offer().status_code, 502)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.final_price), ("new", None))

    def test_the_states_that_come_with_a_letter_cannot_be_set_by_hand(self):
        self.sign_in()
        [record] = self.load()[COLLECTION]
        for status in ("awaiting", "paid"):
            self.assertFalse(self.upsert(COLLECTION, {**record, "status": status})[0]["ok"])

    def test_invoice(self):
        self.sign_in()
        self.offer()
        self.assertEqual(self.act("invoice", sent=True).status_code, 409)  # not paid yet
        self.act("paid")
        self.assertIsNone(self.load()[COLLECTION][0]["invoicedAt"])
        self.assertEqual(self.act("invoice").status_code, 400)
        for _ in range(2):
            self.assertEqual(self.act("invoice", sent=True).json(), {"sent": True})
        self.assertIsNotNone(self.load()[COLLECTION][0]["invoicedAt"])
        self.assertEqual(Order.objects.get(pk=self.order.pk).status, "paid")
        # The offer, the payment and the invoice, once each
        self.assertEqual(CrmRecord.objects.filter(collection="activities").count(), 3)
        self.act("invoice", sent=False)
        self.assertIsNone(self.load()[COLLECTION][0]["invoicedAt"])

    def test_only_for_those_who_may_edit_orders(self):
        self.assertIn(self.client.post(f"/crm-api/merengo/orders/{self.order.pk}/offer/").status_code, (401, 403))
        editor = get_user_model().objects.create_user("szerk2", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk2")
        self.assertEqual(self.offer().status_code, 403)
        self.assertEqual(self.act("invoice", sent=True).status_code, 403)
        self.assertEqual(mail.outbox, [])


@override_settings(**MAIL)
class ExtensionTests(MerengoTestCase):
    def extend(self, **changes):
        [record] = self.load()[COLLECTION]
        return self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/extension/",
            {"years": 1, "price": 3000, "note": "Örülünk!", "until": record["onlineUntil"], **changes},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def deliver(self):
        self.order.status, self.order.email = "delivered", "teszt@pelda.hu"
        self.order.save()

    def test_extended_with_a_letter(self):
        self.sign_in()
        self.assertEqual(self.extend(until=timezone.now().isoformat()).status_code, 409)  # not delivered yet
        self.deliver()
        Order.objects.update(expiry_warned_at=timezone.now())
        before = self.order.online_until()
        shown = self.load()[COLLECTION][0]["onlineUntil"]
        self.assertEqual(self.extend().json(), {"sent": True})
        self.order.refresh_from_db()
        self.assertEqual(self.order.online_until(), years_after(before, 1))
        self.assertIsNone(self.order.expiry_warned_at)
        self.assertEqual(self.extend(until=shown).status_code, 409)  # pressed twice
        [letter] = mail.outbox
        self.assertEqual(letter.to, ["teszt@pelda.hu"])
        for text in (letter.body, letter.alternatives[0][0]):
            self.assertIn(day(self.order.online_until().astimezone(BUDAPEST)), text)
            self.assertIn("Örülünk!", text)

    def test_extended_even_if_the_letter_fails(self):
        self.sign_in()
        self.deliver()
        with mock.patch("merengo.emails._send", side_effect=OSError), self.assertLogs("merengo.offers", "ERROR"):
            self.assertEqual(self.extend().json(), {"sent": False})
        self.order.refresh_from_db()
        self.assertIsNotNone(self.order.extended_until)
        for wrong in ({"years": 0}, {"price": -1}, {"until": None}):
            self.assertEqual(self.extend(**wrong).status_code, 400)

    def test_only_for_those_who_may_edit_orders(self):
        self.deliver()
        editor = get_user_model().objects.create_user("szerk4", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk4")
        response = self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/extension/",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        self.assertEqual(response.status_code, 403)


class PasswordTests(MerengoTestCase):
    def ask(self, **body):
        return self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/password/",
            body,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def test_made_once_and_renewed_when_asked(self):
        self.sign_in()
        self.assertEqual(self.ask().status_code, 409)  # not paid yet
        Order.objects.filter(pk=self.order.pk).update(status="paid")
        first = self.ask().json()
        self.assertEqual(self.ask().json(), first)
        self.assertNotIn(first["password"], str(self.load()))
        second = self.ask(renew=True).json()
        self.assertEqual(second["gift"], first["gift"])
        self.assertNotEqual(second["password"], first["password"])
        url = f"/api/merengo/gifts/{first['gift']}/unlock/"
        for answer, status in ((first, 400), (second, 409)):  # right, but still empty
            sent = self.client.post(url, {"password": answer["password"]}, content_type="application/json")
            self.assertEqual(sent.status_code, status)

    def test_only_for_those_who_may_edit_orders(self):
        Order.objects.filter(pk=self.order.pk).update(status="paid")
        self.assertIn(
            self.client.post(f"/crm-api/merengo/orders/{self.order.pk}/password/").status_code, (401, 403)
        )
        editor = get_user_model().objects.create_user("szerk3", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk3")
        self.assertEqual(self.ask().status_code, 403)


@override_settings(**MAIL)
class GiftTests(MerengoTestCase):
    def path_to(self, action):
        return f"/crm-api/merengo/orders/{self.order.pk}/{action}/"

    def act(self, action, data=None):
        return self.client.post(
            self.path_to(action),
            data or {},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def setUp(self):
        super().setUp()
        self.order.status, self.order.email = "paid", "teszt@pelda.hu"
        self.order.scene_title, self.order.letter = "Te és én", "Szeretlek!"
        self.order.save()
        self.memory = self.order.files.create(kind="memory", cloud_id="m/1", name="m.jpg", note="Mi ketten")
        self.sign_in()

    def ready(self):
        content = self.client.get(self.path_to("gift")).json()["content"]
        content["scene"] = "rozsakert"
        for place in content["places"]:
            place["place"] = "bench"
        return content

    def test_put_together_from_the_order(self):
        first = self.client.get(self.path_to("gift")).json()
        self.assertFalse(first["saved"])
        self.assertIn("/ajandek/", first["url"])
        content = first["content"]
        self.assertEqual((content["title"], content["letter"]), ("Te és én", "Szeretlek!"))
        self.assertIn({"file": self.memory.pk, "caption": "Mi ketten"}, content["photos"])
        self.assertEqual([p["title"] for p in content["places"]], [p["title"] for p in self.order.places])
        saved = self.act("gift", self.ready()).json()
        self.assertEqual((saved["saved"], saved["missing"], saved["url"]), (True, "", first["url"]))

    def test_what_cannot_be_saved(self):
        good = self.ready()
        for wrong in (
            {"photos": [{"file": 999_999, "caption": ""}]},
            {"photos": good["photos"] * 2},
            {"places": good["places"] + good["places"][:1] + [{"title": "x", "place": ""}]},
            {"scene": "../x"},
            {"title": ""},
            {"names": ["Anna"] * 6},
        ):
            self.assertEqual(self.act("gift", {**good, **wrong}).status_code, 400, wrong)
        Order.objects.update(status="new")
        self.assertEqual(self.act("gift", good).status_code, 409)
        self.assertEqual(self.act("deliver").status_code, 409)

    def test_a_scene_with_names_needs_one(self):
        nameless = {**self.ready(), "scene": "nevnap", "names": []}
        self.assertIn("nevek", self.act("gift", nameless).json()["missing"])
        self.assertEqual(self.act("gift", {**nameless, "names": ["Anna"]}).json()["missing"], "")

    def test_handed_over_with_a_letter(self):
        self.assertEqual(self.act("deliver").status_code, 409)  # nothing in it yet
        self.act("gift", self.ready())
        with mock.patch("merengo.emails._send", return_value=False):
            self.assertEqual(self.act("deliver").status_code, 502)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.finished_at), ("paid", None))

        self.assertEqual(self.act("deliver", {"note": "Remélem, <tetszik>!"}).json(), {"sent": True})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "delivered")
        begun = self.order.finished_at
        gift = self.order.gift
        self.assertIsNotNone(gift.sent_at)
        [letter] = mail.outbox
        for text in (letter.body, letter.alternatives[0][0]):
            self.assertIn(gift.url, text)
            self.assertIn(gift.password, text)
            self.assertIn(day(self.order.online_until().astimezone(BUDAPEST)), text)
        self.assertIn("&lt;tetszik&gt;", letter.alternatives[0][0])
        self.assertEqual([a[2] for a in letter.attachments], ["image/png", "application/pdf"])

        self.act("deliver")  # sent again: the two years do not start over
        self.order.refresh_from_db()
        self.assertEqual((len(mail.outbox), self.order.finished_at), (2, begun))

    def upload(self, name="anna", size=1000, arrived=900):
        made = self.act("gift/files", {"name": name, "size": size})
        self.assertEqual(made.status_code, 201, made.content)
        with mock.patch("merengo.storage.arrived", return_value=arrived):
            return made.json(), self.act(f"gift/files/{made.json()['id']}")

    @override_settings(CLOUDINARY_URL="cloudinary://key:secret@test-cloud")
    def test_3d_files_only_for_the_password(self):
        first, done = self.upload()
        self.assertEqual(done.json(), {"id": first["id"], "name": "anna", "size": 900})
        self.assertIn("/raw/upload", first["upload"]["url"])
        self.assertEqual(first["upload"]["fields"]["type"], "authenticated")
        self.assertNotIn("allowed_formats", first["upload"]["fields"])

        # Of the same name: the new one takes its place, once it is there.
        with mock.patch("merengo.storage.delete_file") as delete:
            second, _ = self.upload(arrived=None)
            delete.assert_not_called()
            self.assertEqual([f["id"] for f in self.client.get(self.path_to("gift")).json()["files"]], [first["id"]])
            third, _ = self.upload(arrived=800)
            self.assertEqual(delete.call_count, 2)
        self.act("gift", self.ready())
        gift = self.client.get(self.path_to("gift")).json()
        self.assertEqual(gift["files"], [{"id": third["id"], "name": "anna", "size": 800}])

        self.order.refresh_from_db()
        unlock = f"/api/merengo/gifts/{self.order.gift.slug}/unlock/"
        wrong = self.client.post(unlock, {"password": "rossz"}, content_type="application/json")
        self.assertNotIn("files", wrong.json())
        right = self.client.post(unlock, {"password": self.order.gift.password}, content_type="application/json")
        self.assertRegex(right.json()["files"]["anna"], r"^https://res.cloudinary.com/.*/raw/authenticated/s--.*\.glb$")

        with mock.patch("merengo.storage.delete_file"):
            gone = self.client.delete(
                self.path_to(f"gift/files/{third['id']}"),
                HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
            )
        self.assertEqual(gone.status_code, 204)
        self.assertEqual(self.client.get(self.path_to("gift")).json()["files"], [])

    @override_settings(CLOUDINARY_URL="cloudinary://key:secret@test-cloud")
    def test_3d_files_refused(self):
        for wrong in ({"name": "Anna.glb", "size": 5}, {"name": "../a", "size": 5}, {"name": "a", "size": 11 << 20}, {}):
            self.assertEqual(self.act("gift/files", wrong).status_code, 400, wrong)
        with mock.patch("merengo.storage.delete_file"):
            self.assertEqual(self.upload(arrived=11 << 20)[1].status_code, 400)
        mine, _ = self.upload()
        other = Order.objects.create(status="paid", name="Más", email="mas@pelda.hu")
        self.order = other
        self.assertEqual(self.act(f"gift/files/{mine['id']}").status_code, 404)

    def test_card(self):
        self.client.get(self.path_to("gift"))
        card = self.client.get(self.path_to("card"), HTTP_ACCEPT="image/avif,image/webp")
        self.assertEqual((card.status_code, card["Content-Type"]), (200, "image/png"))

    def test_only_for_those_who_may_edit(self):
        self.client.logout()
        self.assertIn(self.client.get(self.path_to("gift")).status_code, (401, 403))
        self.assertIn(self.client.get(self.path_to("card")).status_code, (401, 403))
        editor = get_user_model().objects.create_user("szerk4", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk4")
        for action in ("gift", "deliver"):
            self.assertEqual(self.act(action).status_code, 403)



@override_settings(**PAYMENT_SETTINGS)
class CardTests(StripeMixin, OfferTests):
    """Everything an offer does, with card payment on; and the payment itself."""

    def setUp(self):
        super().setUp()
        self.fake_stripe()

    def payment(self):
        return Payment.objects.filter(source_id=self.order.pk).first()

    def subjects(self):
        return [letter.subject for letter in mail.outbox]

    def test_offer_paid_by_card(self):
        self.sign_in()
        self.offer()
        payment = self.payment()
        self.assertEqual(payment.amount, 21_500)
        for text in (mail.outbox[0].body, mail.outbox[0].alternatives[0][0]):
            self.assertIn(f"https://merengo.eu/fizetes?id={payment.public_id}", text)
        self.assertEqual(self.checkout(payment).status_code, 200)
        self.assertEqual(self.sessions.all["cs_1"].params["customer_email"], "teszt@pelda.hu")

        self.assertEqual(self.webhook(payment).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.payment), ("paid", "card"))
        self.assertIsNotNone(self.order.paid_at)
        self.assertEqual(
            self.subjects()[1:],
            [f"Megérkezett a fizetésed ({self.order.number})", "Merengő: kifizették kártyával"],
        )
        self.act("paid")  # the letter once more
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment, "card")

    def test_the_offer_stands_until_the_end_of_its_last_day(self):
        self.sign_in()
        self.offer()
        ends = self.payment().expires_at.astimezone(BUDAPEST)
        self.assertEqual((ends.hour, ends.minute), (0, 0))
        self.assertEqual((ends.date() - timezone.now().astimezone(BUDAPEST).date()).days, 9)

    def test_a_new_offer_closes_the_one_before(self):
        self.sign_in()
        self.offer()
        old = self.payment()
        self.checkout(old)
        self.offer(price=30_000)
        self.assertEqual((self.state(old), self.state(self.payment())), ("closed", "open"))
        self.assertEqual(self.sessions.all["cs_1"].status, "expired")

    def test_paying_the_old_price_is_only_reported(self):
        self.sign_in()
        self.offer()
        old = self.payment()
        self.offer(price=30_000)
        self.webhook(old)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "awaiting")
        self.assertIn("ellenőrizd", self.subjects()[-1])
        self.assertIn("pi_1", mail.outbox[-1].body)

    def test_paid_by_transfer_cannot_be_paid_by_card_too(self):
        self.sign_in()
        self.offer()
        payment = self.payment()
        self.checkout(payment)
        self.act("paid")
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment, "transfer")
        self.assertEqual(self.sessions.all["cs_1"].status, "expired")
        self.assertEqual(self.checkout(payment).status_code, 409)

    def test_a_cancelled_order_cannot_be_paid(self):
        self.sign_in()
        self.offer()
        Order.objects.filter(pk=self.order.pk).update(status="cancelled")
        self.assertEqual(self.checkout(self.payment()).status_code, 409)

    def test_no_letter_no_payment(self):
        self.sign_in()
        with mock.patch("merengo.emails._send", return_value=False):
            self.assertEqual(self.offer().status_code, 502)
        self.assertIsNone(self.payment())

    def test_not_offered_while_it_is_off(self):
        self.sign_in()
        for name, value in (("MERENGO_CARD_PAYMENT", False), ("STRIPE_SECRET_KEY", "")):
            with override_settings(**{name: value}):
                self.assertEqual(self.offer().status_code, 200)
        self.assertIsNone(self.payment())
        self.assertNotIn("kártya", mail.outbox[-1].body.lower())
