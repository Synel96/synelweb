import io
import zipfile
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from merengo.cleanup import clean
from merengo.emails import BUDAPEST, day
from merengo.models import Gift, Order, OrderFile, years_after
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
        Gift(order=self.order, sent_at=timezone.now()).renew()
        [record] = self.load()[COLLECTION]
        self.assertTrue(record["handedOver"])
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
                "a fizetés beérkezése után nekikezdünk",
            ):
                self.assertIn(part, text)
        self.assertIn("Teszt &lt;Kft.&gt;", letter.alternatives[0][0])
        self.assertEqual(CrmRecord.objects.get(record_id="deal1").data["value"], 21_500)

        self.assertEqual(self.act("paid").json(), {"sent": True})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "in_progress")
        self.assertIsNotNone(self.order.paid_at)
        self.assertIn("már készítjük", mail.outbox[1].body)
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
        for status in ("awaiting", "paid", "in_progress", "delivered"):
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
        self.assertEqual(Order.objects.get(pk=self.order.pk).status, "in_progress")
        # The offer, the payment and the invoice, once each
        self.assertEqual(CrmRecord.objects.filter(collection="activities").count(), 3)
        self.act("invoice", sent=False)
        self.assertIsNone(self.load()[COLLECTION][0]["invoicedAt"])

    def send_invoice(self, content=b"%PDF-1.7 szamla"):
        return self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/invoice/",
            {"file": SimpleUploadedFile("E-SZ-2026-1.pdf", content, "application/pdf")},
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def test_the_invoice_goes_out_as_a_letter(self):
        self.sign_in()
        self.offer()
        self.assertEqual(self.send_invoice().status_code, 409)  # not paid yet
        self.act("paid")
        mail.outbox.clear()
        self.assertEqual(self.send_invoice(b"<html>").status_code, 400)
        self.assertEqual(self.send_invoice(b"%PDF-" + b"0" * 5 * 1024 * 1024).status_code, 400)
        with (
            mock.patch("merengo.emails._send", side_effect=OSError),
            self.assertLogs("merengo.offers", "ERROR"),
        ):
            self.assertEqual(self.send_invoice().status_code, 502)
        self.assertIsNone(self.load()[COLLECTION][0]["invoicedAt"])
        self.assertEqual(mail.outbox, [])

        self.assertEqual(self.send_invoice().json(), {"sent": True})
        [letter] = mail.outbox
        self.assertEqual(letter.to, ["teszt@pelda.hu"])
        self.assertIn(self.order.number, letter.subject)
        self.assertEqual(
            letter.attachments[0],
            (f"merengo-szamla-{self.order.number}.pdf", b"%PDF-1.7 szamla", "application/pdf"),
        )
        self.assertIsNotNone(self.load()[COLLECTION][0]["invoicedAt"])
        # A corrected one can follow.
        self.assertEqual(self.send_invoice().status_code, 200)
        self.assertEqual(len(mail.outbox), 2)

    def test_only_for_those_who_may_edit_orders(self):
        self.assertIn(self.client.post(f"/crm-api/merengo/orders/{self.order.pk}/offer/").status_code, (401, 403))
        editor = get_user_model().objects.create_user("szerk2", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk2")
        self.assertEqual(self.offer().status_code, 403)
        self.assertEqual(self.act("invoice", sent=True).status_code, 403)
        self.assertEqual(self.send_invoice().status_code, 403)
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
        self.assertNotEqual(second["password"], first["password"])
        Gift.objects.update(slug="m-1007-x7k2", key="K" * 43)
        for answer, status in ((first, 400), (second, 200)):
            sent = self.client.post(
                "/api/merengo/gifts/m-1007-x7k2/unlock/",
                {"password": answer["password"]},
                content_type="application/json",
            )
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
        self.sign_in()
        look = mock.patch("merengo.gifts.requests.head")
        self.head = look.start()
        self.addCleanup(look.stop)
        self.head.return_value = mock.Mock(
            status_code=200, headers={"Content-Type": "application/octet-stream"}
        )

    LINK = "https://merengo.eu/ajandek/m-1007-x7k2#" + "aB3_-" * 8 + "xyz"

    def test_the_link_of_the_finished_work(self):
        self.assertEqual(self.client.get(self.path_to("gift")).json(), {"link": "", "url": "", "sentAt": None})
        self.assertEqual(self.client.get(self.path_to("card")).status_code, 404)
        saved = self.act("gift", {"link": f" {self.LINK} "}).json()
        self.assertEqual((saved["link"], saved["url"]), (self.LINK, "https://merengo.eu/ajandek/m-1007-x7k2"))
        self.head.assert_called_with("https://merengo.eu/ajandekok/m-1007-x7k2/tartalom.bin", timeout=10)

    def test_links_refused(self):
        for wrong in (
            None, 5, "", "https://merengo.eu/ajandek/m-1007-x7k2", self.LINK + "a",
            self.LINK.replace("merengo.eu", "pelda.hu"), self.LINK.replace("m-1007", "../m"),
        ):
            self.assertEqual(self.act("gift", {"link": wrong}).status_code, 400, wrong)
        for answer in (mock.Mock(status_code=404, headers={}), mock.Mock(status_code=200, headers={"Content-Type": "text/html"})):
            self.head.return_value = answer
            self.assertIn("nincs kint", self.act("gift", {"link": self.LINK}).json()["detail"])
        self.head.side_effect = requests.ConnectionError("down")
        with self.assertLogs("merengo.gifts", "ERROR"):
            self.assertEqual(self.act("gift", {"link": self.LINK}).status_code, 409)

    def test_a_link_belongs_to_one_order(self):
        self.act("gift", {"link": self.LINK})
        self.order = Order.objects.create(status="paid", name="Más", email="mas@pelda.hu")
        self.assertIn("másik", self.act("gift", {"link": self.LINK}).json()["detail"])
        Order.objects.update(status="new")
        self.assertEqual(self.act("gift", {"link": self.LINK}).status_code, 409)
        self.assertEqual(self.act("deliver").status_code, 409)

    def test_handed_over_with_a_letter(self):
        self.assertEqual(self.act("deliver").status_code, 409)  # no link yet
        self.act("gift", {"link": self.LINK})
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
            self.assertNotIn(gift.key, text)
            self.assertIn(gift.password, text)
            self.assertIn(day(self.order.online_until().astimezone(BUDAPEST)), text)
        self.assertIn("&lt;tetszik&gt;", letter.alternatives[0][0])
        self.assertEqual([a[2] for a in letter.attachments], ["image/png", "application/pdf"])

        self.act("deliver")  # sent again: the two years do not start over
        self.order.refresh_from_db()
        self.assertEqual((len(mail.outbox), self.order.finished_at), (2, begun))

    def test_in_the_language_of_the_order(self):
        Order.objects.filter(pk=self.order.pk).update(language="de")
        self.assertEqual(self.act("gift", {"link": self.LINK}).json()["url"], "https://merengo.eu/de/geschenk/m-1007-x7k2")
        self.act("deliver")
        self.assertIn("https://merengo.eu/de/geschenk/m-1007-x7k2", mail.outbox[0].body)
        self.assertEqual([a[0] for a in mail.outbox[0].attachments], ["merengo-qr-karte.png", "merengo-qr-karte-a4.pdf"])

    def test_card(self):
        self.act("gift", {"link": self.LINK})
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


@override_settings(**MAIL)
class DeleteTests(MerengoTestCase):
    def setUp(self):
        super().setUp()
        Order.objects.filter(pk=self.order.pk).update(email="teszt@pelda.hu")
        CrmRecord.objects.create(collection="deals", record_id="deal1", data={"id": "deal1", "value": 1})
        files = mock.patch("merengo.storage.delete_all")
        self.files = files.start()
        self.addCleanup(files.stop)

    def delete(self, **body):
        return self.client.post(
            f"/crm-api/merengo/orders/{self.order.pk}/delete/",
            body,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def exists(self):
        return Order.objects.filter(pk=self.order.pk).exists()

    def test_deleted_with_a_letter(self):
        self.sign_in()
        self.load()
        Gift.objects.create(order=self.order, password="x", changed_at=timezone.now())
        self.assertEqual(self.delete(note="Sajnáljuk <3").json(), {"sent": True})
        self.assertFalse(self.exists() or OrderFile.objects.exists() or Gift.objects.exists())
        self.files.assert_called_once()
        [letter] = mail.outbox
        self.assertEqual(letter.to, ["teszt@pelda.hu"])
        html = letter.alternatives[0][0]
        for text in (letter.body, html):
            self.assertIn(self.order.number, text)
            self.assertIn("Fizetned nem kell", text)
        self.assertIn("Sajnáljuk <3", letter.body)
        self.assertIn("Sajnáljuk &lt;3", html)
        self.assertEqual(self.load()[COLLECTION], [])
        self.assertFalse(CrmLink.objects.filter(collection="merengo-orders", object_id=self.order.pk).exists())
        [activity] = CrmRecord.objects.filter(collection="activities")
        self.assertIn("Rendelés törölve", activity.data["body"])
        self.assertIn(self.order.number, AuditEntry.objects.get(collection=COLLECTION, action="delete").title)
        self.assertEqual(self.delete().status_code, 404)

    def test_the_letter_after_a_payment(self):
        self.sign_in()
        Order.objects.filter(pk=self.order.pk).update(status="paid", paid_at=timezone.now(), final_price=21_500)
        self.delete()
        for text in (mail.outbox[0].body, mail.outbox[0].alternatives[0][0]):
            self.assertIn("21\u00a0500 Ft", text)
            self.assertNotIn("Fizetned nem kell", text)

    def test_kept_if_the_letter_fails(self):
        self.sign_in()
        with mock.patch("merengo.emails._send", side_effect=OSError), self.assertLogs("merengo.offers", "ERROR"):
            self.assertEqual(self.delete().status_code, 502)
        self.assertTrue(self.exists())
        self.files.assert_not_called()
        self.assertEqual(self.delete(letter=False).json(), {"sent": False})
        self.assertFalse(self.exists())
        self.assertEqual(mail.outbox, [])

    def test_files_that_cannot_be_deleted_now(self):
        self.sign_in()
        self.files.side_effect = OSError
        with self.assertLogs("merengo.cleanup", "ERROR"):
            self.assertEqual(self.delete().status_code, 200)
        self.assertEqual(self.load()[COLLECTION], [])
        self.assertTrue(self.exists())
        self.files.side_effect = None
        clean()
        self.assertFalse(self.exists())

    def test_a_delivered_one_stays(self):
        self.sign_in()
        Order.objects.filter(pk=self.order.pk).update(status="delivered", finished_at=timezone.now())
        self.assertEqual(self.delete().status_code, 409)
        self.assertTrue(self.exists())
        self.assertEqual(self.delete(delivered=True).json(), {"sent": False})
        self.assertFalse(self.exists())
        self.assertEqual(mail.outbox, [])

    def test_only_for_those_who_may_delete(self):
        user = get_user_model().objects.create_user("munkatars", password="titok-12345", is_staff=True)
        for role in ("employee", "editor"):
            CrmProfile.objects.update_or_create(user=user, defaults={"role": role})
            self.sign_in("munkatars")
            self.assertEqual(self.delete().status_code, 403)
        self.assertTrue(self.exists())



class PackageTests(MerengoTestCase):
    def path(self, what):
        return f"/crm-api/merengo/orders/{self.order.pk}/{what}/"

    def setUp(self):
        super().setUp()
        OrderFile.objects.create(
            order=self.order, kind="memory", cloud_id="merengo/a/m", name="IMG_1.HEIC", format="heic", note="Mi: a tónál/este"
        )
        OrderFile.objects.create(order=self.order, kind="model", cloud_id="merengo/a/b", name="b.jpg", figure=2)
        Order.objects.filter(pk=self.order.pk).update(email="titkos@pelda.hu", phone="+361", letter="Szeretlek!")

    def package(self):
        response = self.client.get(self.path("package"), HTTP_ACCEPT="text/html")
        self.assertIn(f"merengo-{self.order.number}.zip", response["Content-Disposition"])
        package = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
        self.assertIsNone(package.testzip())
        return {name.split("/", 1)[1]: package.read(name) for name in package.namelist()}

    def test_everything_in_folders(self):
        self.sign_in()
        with mock.patch("merengo.package.requests.get", return_value=mock.Mock(content=b"kep!")):
            files = self.package()
        self.assertEqual(files["01 Fő helyszín - Egyedi helyszín (felárral)/01 Mi a tónál este.heic"], b"kep!")
        self.assertIn("02 1. helyszín - Capri/01 place", files)
        self.assertIn("02 1. helyszín - Capri/02 zene - audio", files)
        self.assertIn("06 Kisállat 2 - Bodri/01 b.jpg", files)
        text = files["leiras.txt"].decode("utf-8-sig")
        self.assertEqual(self.client.get(self.path("brief")).json(), {"text": text})
        for part in (self.order.number, "Itt kezdődött.", "Pachelbel: Kánon", "Fehér mancsok.", "Szeretlek!", "Mi: a tónál/este"):
            self.assertIn(part, text)
        for private in ("titkos", "+361", "http"):
            self.assertNotIn(private, text)

    def test_what_cannot_be_fetched_is_listed(self):
        self.sign_in()
        with (
            mock.patch("merengo.package.requests.get", side_effect=requests.ConnectionError),
            self.assertLogs("merengo.package", "WARNING"),
        ):
            files = self.package()
        self.assertEqual(sorted(files), ["HIANYZO FAJLOK.txt", "leiras.txt"])
        self.assertIn("Mi a tónál este", files["HIANYZO FAJLOK.txt"].decode("utf-8-sig"))

    def test_only_for_those_who_may_see_orders(self):
        for what in ("package", "brief"):
            self.assertEqual(self.client.get(self.path(what)).status_code, 401)
        editor = get_user_model().objects.create_user("szerk5", password="titok-12345", is_staff=True)
        CrmProfile.objects.update_or_create(user=editor, defaults={"role": "editor"})
        self.sign_in("szerk5")
        for what in ("package", "brief"):
            self.assertEqual(self.client.get(self.path(what)).status_code, 403)
        self.assertEqual(mail.outbox, [])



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
        self.assertEqual((self.order.status, self.order.payment), ("in_progress", "card"))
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

    def test_a_deleted_order_cannot_be_paid(self):
        self.sign_in()
        self.offer()
        payment = self.payment()
        self.checkout(payment)
        with mock.patch("merengo.storage.delete_all"):
            self.assertEqual(self.act("delete").status_code, 200)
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
