import re
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from cloudinary.utils import api_sign_request
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from crm.models import CrmLink, CrmRecord

from packages.models import ExchangeRate
from payments import sources

from . import card, cards, cleanup, emails, expiry, passwords, storage
from .emails import BUDAPEST, SCENE_IMAGES, day, moment
from .models import Gift, Order, OrderFile, Withdrawal, years_after
from .notifications import announce, announce_withdrawal, summary
from .prices import forints, price_of
from .translations import texts, translate

URL = "/api/merengo/orders/"
ORIGIN = "https://merengo.eu"
MB = 1024 * 1024
ACCOUNT = {"CLOUD_NAME": "test-cloud", "API_KEY": "123", "API_SECRET": "top-secret"}

FORM = {
    "name": "Teszt Elek",
    "email": "teszt@pelda.hu",
    "phone": "",
    "occasion": "valentin",
    "scene": "rozsakert",
    "card": "hazassag",
    "sceneIdea": "",
    "sceneTitle": "Te és én",
    "places": [{"title": "Első randi", "story": "Egy tóparton, egy esős délutánon."}],
    "neededBy": None,
    "recipient": "A páromnak",
    "letter": "Szeretlek!",
    "names": ["Anna"],
    "consent": True,
}


BILLING = {
    "name": "Teszt Elek",
    "taxNumber": "",
    "country": "Magyarország",
    "zip": "9400",
    "city": "Sopron",
    "address": "Fő tér 1.",
}


# With music of their own, which earlier orders have and new ones may get again.
@override_settings(CLOUDINARY_STORAGE=ACCOUNT, MERENGO_MAX_AUDIOS=6)
class OrderTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        for name in ("resources", "delete_resources_by_prefix"):
            patcher = mock.patch(f"cloudinary.api.{name}")
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        patcher = mock.patch("cloudinary.uploader.destroy")
        self.destroy = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("merengo.views.announce")
        self.announce = patcher.start()
        self.addCleanup(patcher.stop)
        self.arrived = {}
        self.resources.side_effect = lambda resource_type, **kwargs: {
            "resources": self.arrived.get(resource_type, [])
        }

    def post(self, url, data=None, **headers):
        # secure: production settings redirect plain HTTP to HTTPS.
        return self.client.post(url, data or {}, format="json", secure=True, **headers)

    def start(self):
        body = self.post(URL).json()
        self.token = body["token"]
        self.url = f"{URL}{body['id']}/"
        return Order.objects.get(public_id=body["id"])

    def add(self, kind="memory", size=MB, arrives=True, real_size=None):
        response = self.post(
            f"{self.url}files/", {"token": self.token, "kind": kind, "name": f"a.{kind}", "size": size}
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        if arrives:
            self.arrived.setdefault("video" if kind == "audio" else "image", []).append(
                {
                    "public_id": body["upload"]["fields"]["public_id"],
                    "format": "mp3" if kind == "audio" else "jpg",
                    "bytes": real_size or size,
                }
            )
        return body

    def place(self):
        order = Order.objects.get(public_id=self.url.split("/")[-2])
        there = order.files.filter(kind="place").first()
        return {"id": there.pk if there else self.add("place")["id"], "place": 1, "note": ""}

    def submit(self, files, place=True, **changes):
        """Sends the order in; with a picture of the place unless told otherwise."""
        if place and files:
            files = [self.place(), *files]
        files = [{"note": "Mi ketten", **file} for file in files]
        payload = {**FORM, "token": self.token, "files": files, **changes}
        with self.captureOnCommitCallbacks(execute=True):
            return self.post(f"{self.url}submit/", payload)


class UploadTests(OrderTestCase):
    def test_start_gives_a_token_and_stores_only_its_hash(self):
        order = self.start()
        self.assertEqual(order.status, "draft")
        self.assertNotIn(self.token, order.token_hash)
        self.assertTrue(order.owned_by(self.token))

    @override_settings(CLOUDINARY_STORAGE={})
    def test_start_without_storage(self):
        response = self.post(URL)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Order.objects.exists())

    def test_upload_is_signed_for_one_private_file(self):
        order = self.start()
        upload = self.add()["upload"]
        fields = upload["fields"]
        self.assertEqual(upload["url"], "https://api.cloudinary.com/v1_1/test-cloud/image/upload")
        self.assertEqual(fields["type"], "authenticated")
        self.assertEqual(fields["overwrite"], "false")
        self.assertTrue(fields["public_id"].startswith(f"merengo/{order.public_id}/"))
        signed = {k: v for k, v in fields.items() if k not in ("api_key", "signature")}
        self.assertEqual(fields["signature"], api_sign_request(signed, "top-secret"))
        self.assertNotIn("top-secret", str(upload))

    def test_sound_is_uploaded_as_sound(self):
        self.start()
        upload = self.add("audio")["upload"]
        self.assertTrue(upload["url"].endswith("/video/upload"))
        self.assertNotIn("mp4", upload["fields"]["allowed_formats"])

    @override_settings(MERENGO_MAX_AUDIOS=0)
    def test_no_music_of_their_own_for_now(self):
        self.start()
        file = {"token": self.token, "kind": "audio", "name": "a.mp3", "size": 1}
        response = self.post(f"{self.url}files/", file)
        self.assertEqual((response.status_code, response.json()["code"]), (400, "too_many"))
        image = self.add()
        response = self.submit([{"id": image["id"]}], sceneMusic="elso-tanc")
        self.assertEqual(response.status_code, 200, response.content)

    def test_nothing_works_without_the_token(self):
        self.start()
        file = self.add()
        paths = ("files/", f"files/{file['id']}/remove/", "submit/")
        for path in paths:
            for token in ("wrong", None, 5):
                with self.subTest(path=path, token=token):
                    self.assertEqual(self.post(self.url + path, {"token": token}).status_code, 404)
        self.destroy.assert_not_called()

    def test_a_token_only_opens_its_own_order(self):
        self.start()
        others = self.url
        self.start()
        response = self.post(f"{others}files/", {"token": self.token, "kind": "memory", "name": "a", "size": 1})
        self.assertEqual(response.status_code, 404)

    def test_a_file_of_another_order_cannot_be_removed(self):
        self.start()
        theirs = self.add()
        self.start()
        self.post(f"{self.url}files/{theirs['id']}/remove/", {"token": self.token})
        self.assertTrue(OrderFile.objects.filter(pk=theirs["id"]).exists())
        self.destroy.assert_not_called()

    def test_limits(self):
        self.start()
        file = {"token": self.token, "kind": "audio", "name": "a.mp3", "size": 21 * MB}
        response = self.post(f"{self.url}files/", file)
        self.assertEqual((response.status_code, response.json()["code"]), (400, "too_large"))
        for _ in range(6):
            self.add("audio")
        response = self.post(f"{self.url}files/", {**file, "size": 1})
        self.assertEqual((response.status_code, response.json()["code"]), (400, "too_many"))
        self.add("memory")

    @override_settings(MERENGO_MAX_IMAGES=1, MERENGO_MAX_PLACE_IMAGES=0, MERENGO_MAX_MODEL_IMAGES=1, MERENGO_MAX_AUDIOS=0)
    def test_removing_frees_a_place_but_not_forever(self):
        self.start()
        for _ in range(6):
            file = self.add()
            self.post(f"{self.url}files/{file['id']}/remove/", {"token": self.token})
        self.assertEqual(self.destroy.call_count, 6)
        response = self.post(
            f"{self.url}files/", {"token": self.token, "kind": "memory", "name": "a", "size": 1}
        )
        self.assertEqual(response.json()["code"], "too_many")

    def test_an_old_draft_takes_no_more_files(self):
        order = self.start()
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=2, minutes=1))
        response = self.post(
            f"{self.url}files/", {"token": self.token, "kind": "memory", "name": "a", "size": 1}
        )
        self.assertEqual((response.status_code, response.json()["code"]), (410, "expired"))

    def test_starting_is_limited_per_visitor(self):
        for _ in range(5):
            self.assertEqual(self.post(URL, HTTP_FLY_CLIENT_IP="1.1.1.1").status_code, 201)
        # A made-up forwarding header does not get around it.
        blocked = self.post(URL, HTTP_FLY_CLIENT_IP="1.1.1.1", HTTP_X_FORWARDED_FOR="9.9.9.9")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(self.post(URL, HTTP_FLY_CLIENT_IP="2.2.2.2").status_code, 201)


class SubmitTests(OrderTestCase):
    def test_submit(self):
        order = self.start()
        image, song = self.add(), self.add("audio")
        response = self.submit([{"id": image["id"]}, {"id": song["id"], "note": "A tóparthoz"}])
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual((order.status, order.name, order.occasion), ("new", "Teszt Elek", "valentin"))
        self.assertEqual((order.scene_title, order.places), (FORM["sceneTitle"], FORM["places"]))
        self.assertIsNotNone(order.submitted_at)
        saved = order.files.get(kind="audio")
        self.assertEqual((saved.note, saved.format, saved.size), ("A tóparthoz", "mp3", MB))
        self.assertFalse(order.reference)  # never without asking
        self.assertEqual(order.language, "hu")
        self.announce.assert_called_once()

        # The first answer got lost: sending again is fine and changes nothing.
        self.assertEqual(self.submit([{"id": image["id"]}], name="Más Valaki").status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.name, "Teszt Elek")
        self.announce.assert_called_once()
        response = self.post(
            f"{self.url}files/", {"token": self.token, "kind": "memory", "name": "a", "size": 1}
        )
        self.assertEqual((response.status_code, response.json()["code"]), (409, "already_sent"))

    def test_price_and_music(self):
        order = self.start()
        image = self.add()
        place = {**FORM["places"][0], "music": "satie-gymnopedie"}
        figures = [{"kind": "pet", "name": "Bodri", "about": "Fehér mancsok."}] * 2
        files = [{"id": image["id"]}]
        files += [{"id": self.add("place")["id"], "place": i} for i in (1, 2, 3, 4)]
        files += [{"id": self.add("model")["id"], "figure": i} for i in (1, 2)]
        response = self.submit(
            files,
            place=False,
            prices="2026-12",
            places=[place] * 4,
            figures=figures,
            sceneMusic="csendes-ej",
            price={"total": 1},
        )
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual((order.scene_music, order.places[3]["music"]), ("csendes-ej", "satie-gymnopedie"))
        self.assertEqual(
            order.price,
            {
                "list": "2026-12",
                "lines": [
                    {"name": "Alapcsomag", "amount": 12_500},
                    {"name": "2 további helyszín", "amount": 5_000},
                    {"name": "1 további kisállat", "amount": 2_000},
                ],
                "total": 19_500,
                "atLeast": False,
            },
        )

    def test_pets_cost_extra_on_the_new_list(self):
        figures = [{"kind": kind} for kind in ("person", "person", "pet")]
        order = Order(figures=figures, price=price_of("2027-01", "rozsakert", [], figures))
        self.assertEqual(order.price["lines"][1:], [{"name": "1 kisállat", "amount": 2_000}])
        self.assertEqual((order.price["total"], order.extras()), (14_500, ["1 kisállat"]))
        self.assertEqual(price_of("2027-01b", "rozsakert", [], figures)["total"], 17_000)
        family = [{"kind": kind} for kind in ("person", "person", "person", "pet")]
        self.assertEqual(
            price_of("2027-01c", "rozsakert", [], family)["lines"][1:],
            [{"name": "1 további személy", "amount": 3_500}, {"name": "1 kisállat", "amount": 2_000}],
        )
        order.price = price_of("2026-12", "rozsakert", [], figures)
        self.assertEqual((order.price["total"], order.extras()), (12_500, []))

    def test_every_occasion_has_a_card(self):
        for occasion in ("valentin", "nonap", "anyaknapja", "evfordulo", "szuletesnap", "nevnap", "karacsony", "egyeb"):
            order = self.start()
            response = self.submit([{"id": self.add()["id"]}], occasion=occasion, card=occasion)
            self.assertEqual(response.status_code, 200, response.content)
            order.refresh_from_db()
            self.assertEqual((order.occasion, order.card), (occasion, occasion))
            cache.clear()  # the limit per visitor

    def test_every_ready_scene_has_a_picture_for_the_receipt(self):
        ready = [scene for scene in Order.Scene if scene != Order.Scene.CUSTOM]
        self.assertCountEqual(SCENE_IMAGES, ready)

    def test_the_jazz_and_strings(self):
        for music in ("bar-jazz", "kavezo", "igeret", "bach-cselloszvit"):
            self.start()
            response = self.submit([{"id": self.add()["id"]}], sceneMusic=music)
            self.assertEqual(response.status_code, 200, response.content)
            cache.clear()  # the limit per visitor

    def test_the_music_of_the_new_scenes(self):
        for scene, music in (("anyaknapja", "brahms-bolcsodal"), ("konyha", "bach-preludium"), ("lugas", "pachelbel-kanon"), ("kertibuli", "szuletesnapi"), ("viragbolt", "pachelbel-kanon"), ("nevnap", "vivaldi-tavasz"), ("hosno", "beethoven-oromoda"), ("tulipan", "vivaldi-tavasz"), ("kandallo", "jingle-bells")):
            order = self.start()
            response = self.submit([{"id": self.add()["id"]}], scene=scene, sceneMusic=music)
            self.assertEqual(response.status_code, 200, response.content)
            order.refresh_from_db()
            self.assertEqual((order.scene, order.scene_music), (scene, music))
            cache.clear()  # the limit per visitor

    def test_billing(self):
        order = self.start()
        response = self.submit(
            [{"id": self.add()["id"]}], billing=BILLING, payment="transfer", earlyStart=True
        )
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual((order.billing, order.payment, order.early_start), (BILLING, "transfer", True))

    def test_required_fields(self):
        order = self.start()
        files = [{"id": self.add()["id"]}]
        for change in (
            {"consent": False},
            {"name": ""},
            {"email": "nem-email"},
            {"occasion": "nincs-ilyen"},
            {"scene": ""},
            {"card": "ufo"},
            {"prices": "1999"},
            {"sceneMusic": "sláger"},
            {"places": [{**FORM["places"][0], "music": "sláger"}]},
            {"sceneIdea": "rövid", "scene": "egyedi"},
            {"sceneTitle": " "},
            {"sceneTitle": "a" * 41},
            {"places": []},
            {"places": [{"title": "", "story": "Egy esős délután."}]},
            {"places": [{"title": "Első randi", "story": "rövid"}]},
            {"places": FORM["places"] * 6},
            {"neededBy": "2020-01-01"},
            {"billing": {**BILLING, "zip": ""}},
            {"payment": "card"},
            {"files": []},
        ):
            with self.subTest(change=change):
                payload = {"files": files, **change}
                response = self.submit(**payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn(next(iter(change)), response.json())
        order.refresh_from_db()
        self.assertEqual((order.status, order.name), ("draft", ""))

    def test_own_scene(self):
        for scene, kept in (("egyedi", "A móló, ahol megkérte a kezem."), ("karacsony", "")):
            order = self.start()
            file = self.add()
            idea = "A móló, ahol megkérte a kezem."
            response = self.submit([{"id": file["id"]}], scene=scene, sceneIdea=idea)
            self.assertEqual(response.status_code, 200, response.content)
            order.refresh_from_db()
            self.assertEqual((order.scene, order.scene_idea), (scene, kept))

    def test_the_language_they_ordered_in(self):
        order = self.start()
        self.submit([{"id": self.add()["id"]}], language="de")
        order.refresh_from_db()
        self.assertEqual(order.language, "de")

    def test_may_be_shown_as_a_reference(self):
        order = self.start()
        self.assertEqual(self.submit([{"id": self.add()["id"]}], reference=True).status_code, 200)
        order.refresh_from_db()
        self.assertTrue(order.reference)

    def test_a_file_that_never_arrived(self):
        self.start()
        there, lost = self.add(), self.add(arrives=False)
        response = self.submit([{"id": there["id"]}, {"id": lost["id"]}])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"code": "files_missing", "files": [lost["id"]]})
        # Without it the order goes through.
        self.assertEqual(self.submit([{"id": there["id"]}]).status_code, 200)
        self.assertEqual(OrderFile.objects.filter(kind="memory").count(), 1)

    def test_a_file_larger_than_it_said_is_deleted(self):
        order = self.start()
        fine, huge = self.add(), self.add(real_size=11 * MB)
        response = self.submit([{"id": fine["id"]}, {"id": huge["id"]}])
        self.assertEqual((response.status_code, response.json()["code"]), (400, "too_large"))
        self.destroy.assert_called_once()
        self.assertEqual([f.pk for f in order.files.filter(kind="memory")], [fine["id"]])
        order.refresh_from_db()
        self.assertEqual(order.status, "draft")

    def test_needs_a_memory_and_a_picture_of_every_place(self):
        self.start()
        response = self.submit([{"id": self.add("audio")["id"]}])
        self.assertEqual((response.status_code, response.json()["code"]), (400, "no_memories"))

        order = self.start()
        memory, first, second = (self.add(kind)["id"] for kind in ("memory", "place", "place"))
        two = FORM["places"] * 2
        for places in ((None, None), (1, 1), (2, 2), (1, 3)):
            with self.subTest(places=places):
                files = [{"id": memory}, {"id": first, "place": places[0]}, {"id": second, "place": places[1]}]
                response = self.submit(files, place=False, places=two)
                self.assertEqual((response.status_code, response.json()["code"]), (400, "no_place_images"))
        files = [{"id": memory, "place": 1}, {"id": first, "place": 2}, {"id": second, "place": 1}]
        self.assertEqual(self.submit(files, place=False, places=two).status_code, 200)
        self.assertEqual([file.place for file in order.files.all()], [None, 2, 1])

    def test_music_belongs_to_a_place_or_the_main_scene(self):
        order = self.start()
        memory, main, first = self.add(), self.add("audio"), self.add("audio")
        files = [{"id": memory["id"]}, {"id": main["id"]}, {"id": first["id"], "place": 1}]
        self.assertEqual(self.submit(files).status_code, 200)
        self.assertEqual([file.place for file in order.files.filter(kind="audio")], [None, 1])

    def test_every_figure_needs_a_picture(self):
        order = self.start()
        memory, first, second = (self.add(kind)["id"] for kind in ("memory", "model", "model"))
        figures = [
            {"kind": "person", "name": "Anna", "about": "Göndör haj, piros kabát."},
            {"kind": "pet", "name": "Bodri", "about": "Fehér mancsok, lógó fül."},
        ]
        for numbers in ((None, None), (1, 1), (1, 3)):
            with self.subTest(numbers=numbers):
                files = [{"id": memory}, {"id": first, "figure": numbers[0]}, {"id": second, "figure": numbers[1]}]
                response = self.submit(files, figures=figures)
                self.assertEqual((response.status_code, response.json()["code"]), (400, "no_figure_images"))
        for wrong in ({"kind": "ufo"}, {"name": " "}, {"about": "rövid"}):
            response = self.submit([{"id": memory}], figures=[{**figures[0], **wrong}])
            self.assertIn("figures", response.json())
        files = [{"id": memory}, {"id": first, "figure": 2, "note": ""}, {"id": second, "figure": 1, "note": ""}]
        self.assertEqual(self.submit(files, figures=figures).status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.figures, figures)
        self.assertEqual([file.figure for file in order.files.filter(kind="model")], [2, 1])

    def test_every_picture_needs_a_note(self):
        order = self.start()
        named, unnamed, song = self.add(), self.add(), self.add("audio")
        files = [{"id": named["id"]}, {"id": unnamed["id"], "note": "  "}, {"id": song["id"], "note": ""}]
        response = self.submit(files)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"code": "notes_missing", "files": [unnamed["id"]]})
        self.assertEqual(order.files.count(), 4)  # with the one of the place
        files[1]["note"] = "Anna és Bence"
        self.assertEqual(self.submit(files).status_code, 200)

    def test_cloudinary_down(self):
        order = self.start()
        file = self.add()
        self.resources.side_effect = RuntimeError("down")
        with self.assertLogs("merengo.views", "ERROR"):
            response = self.submit([{"id": file["id"]}])
        self.assertEqual((response.status_code, response.json()["code"]), (503, "unavailable"))
        order.refresh_from_db()
        self.assertEqual((order.status, order.files.count()), ("draft", 2))

    def test_a_field_filled_in_by_the_browser_does_not_lose_the_order(self):
        order = self.start()
        response = self.submit([{"id": self.add()["id"]}], company="Kiss Kft.")
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, "new")
        self.announce.assert_called_once()


class CorsTests(OrderTestCase):
    def preflight(self, path):
        return self.client.options(
            path,
            secure=True,
            HTTP_ORIGIN=ORIGIN,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type",
        )

    def test_merengo_may_only_order_and_pay(self):
        self.assertEqual(self.preflight(URL).headers.get("Access-Control-Allow-Origin"), ORIGIN)
        self.assertEqual(self.post(URL, HTTP_ORIGIN=ORIGIN).headers["Access-Control-Allow-Origin"], ORIGIN)
        payment = "/api/payments/00000000-0000-4000-8000-000000000000/checkout/"
        self.assertEqual(self.preflight(payment).headers.get("Access-Control-Allow-Origin"), ORIGIN)
        with mock.patch("packages.currency.fetch_rates", return_value={}):
            rates = self.client.get("/api/exchange-rates/", secure=True, HTTP_ORIGIN=ORIGIN)
        self.assertEqual(rates.headers["Access-Control-Allow-Origin"], ORIGIN)
        for path in ("/crm-api/auth/me/", "/api/quote-requests/"):
            self.assertNotIn("Access-Control-Allow-Origin", self.preflight(path).headers)

    def test_others_may_not(self):
        response = self.post(URL, HTTP_ORIGIN="https://masik.example")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)


class CleanupTests(OrderTestCase):
    def order(self, status, days, **fields):
        order, _ = Order.start()
        OrderFile.objects.create(order=order, kind="memory", cloud_id=f"x/{order.pk}", name="a.jpg")
        then = timezone.now() - timedelta(days=days)
        Order.objects.filter(pk=order.pk).update(
            **{"status": status, "created_at": then, "submitted_at": then, **fields}
        )
        return order

    def test_what_is_deleted(self):
        ago = timezone.now() - timedelta(days=31)
        old = self.order("delivered", 60, finished_at=ago)
        cancelled = self.order("cancelled", 60, finished_at=ago)
        abandoned = self.order("draft", 4, submitted_at=None)
        kept = [
            self.order("delivered", 60, finished_at=timezone.now() - timedelta(days=29)),
            self.order("new", 400),
            self.order("in_progress", 400),
            self.order("draft", 1, submitted_at=None),
            self.order("draft", 400),  # sent in, then set back by mistake
        ]
        self.assertEqual(cleanup.clean(), 3)
        for order in (old, cancelled):
            order.refresh_from_db()
            self.assertEqual(order.files.count(), 0)
            self.assertIsNotNone(order.files_deleted_at)
        self.assertFalse(Order.objects.filter(pk=abandoned.pk).exists())
        self.assertTrue(all(order.files.count() == 1 for order in kept))
        prefixes = {call.args[0] for call in self.delete_resources_by_prefix.call_args_list}
        self.assertEqual(prefixes, {storage.folder(o) for o in (old, cancelled, abandoned)})
        types = {call.kwargs["resource_type"] for call in self.delete_resources_by_prefix.call_args_list}
        self.assertEqual(types, {"image", "video"})
        self.assertEqual(cleanup.clean(), 0)

    def test_a_delivered_order_is_kept_for_two_years(self):
        ago = timezone.now() - timedelta(days=690)
        order = self.order("delivered", 710, finished_at=ago, files_deleted_at=ago)
        with mock.patch("merengo.emails._send", return_value=True) as send, mock.patch("crm.push.send"):
            self.assertEqual(expiry.warn(), 1)
            self.assertEqual(expiry.warn(), 0)  # only once
        self.assertEqual(send.call_count, 1)
        order.refresh_from_db()
        self.assertEqual(order.online_until(), years_after(ago, 2))
        cleanup.clean()
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        ago = timezone.now() - timedelta(days=732)
        Order.objects.update(finished_at=ago, expiry_warned_at=timezone.now() - timedelta(days=46))
        self.assertEqual(cleanup.clean(), 1)
        self.assertFalse(Order.objects.exists())

    def test_too_early_to_warn(self):
        self.order("delivered", 690, finished_at=timezone.now() - timedelta(days=683))
        self.order("cancelled", 760, finished_at=timezone.now() - timedelta(days=750))
        self.assertEqual(expiry.warn(), 0)

    def test_nothing_is_deleted_until_the_customer_was_told(self):
        ago = timezone.now() - timedelta(days=800)
        order = self.order("delivered", 810, finished_at=ago, files_deleted_at=ago)
        for outcome in ({"return_value": False}, {"side_effect": OSError}):
            with (
                mock.patch("merengo.emails._send", **outcome),
                mock.patch("crm.push.send") as push,
                self.assertLogs("merengo.expiry", "ERROR"),
            ):
                self.assertEqual(expiry.warn(), 0)
            self.assertIn("nem ment el", push.call_args.args[0]["body"])
            self.assertEqual(cleanup.clean(), 0)
        with mock.patch("merengo.emails._send", return_value=True) as send, mock.patch("crm.push.send"):
            self.assertEqual(expiry.warn(), 1)
        order.refresh_from_db()
        # Told late, so it gets its 30 days, and the letter says so.
        self.assertEqual(order.online_until(), order.expiry_warned_at + timedelta(days=30))
        self.assertEqual(send.call_args.args[3]["until"], day(order.online_until().astimezone(BUDAPEST)))
        self.assertEqual(cleanup.clean(), 0)

    def test_the_letter_about_the_end(self):
        ago = timezone.now() - timedelta(days=690)
        order = self.order("delivered", 710, finished_at=ago, name="Te & én", email="teszt@pelda.hu")
        with override_settings(**MAILBOX), mock.patch("crm.push.send"):
            self.assertEqual(expiry.warn(), 1)
        letter = next(letter for letter in mail.outbox if letter.to == ["teszt@pelda.hu"])
        for text in (letter.body, letter.alternatives[0][0]):
            self.assertIn(day(years_after(ago, 2).astimezone(BUDAPEST)), text)
            self.assertIn("2\u00a0500 Ft", text)
            self.assertIn(order.number, text)
        self.assertIn("Te &amp; én", letter.alternatives[0][0])

    def test_an_extended_one_is_kept_and_warned_of_again(self):
        ago = timezone.now() - timedelta(days=750)
        order = self.order("delivered", 760, finished_at=ago, files_deleted_at=ago)
        Order.objects.update(expiry_warned_at=timezone.now() - timedelta(days=60))
        order.refresh_from_db()
        order.extend(1)
        order.save()
        # Its end has passed already, so the year starts today.
        self.assertIn((order.online_until() - timezone.now()).days, (364, 365))
        self.assertEqual((expiry.warn(), cleanup.clean()), (0, 0))
        Order.objects.update(extended_until=timezone.now() + timedelta(days=44))
        with mock.patch("merengo.emails._send", return_value=True), mock.patch("crm.push.send"):
            self.assertEqual(expiry.warn(), 1)
        self.assertEqual(cleanup.clean(), 0)
        Order.objects.update(
            extended_until=timezone.now() - timedelta(days=1), expiry_warned_at=timezone.now() - timedelta(days=46)
        )
        self.assertEqual(cleanup.clean(), 1)

    def test_two_years_from_a_leap_day(self):
        leap = timezone.now().replace(year=2028, month=2, day=29)
        self.assertEqual((years_after(leap, 2).month, years_after(leap, 2).day), (3, 1))

    def test_a_year_later_a_cancelled_order_is_gone(self):
        ago = timezone.now() - timedelta(days=366)
        gone = self.order("cancelled", 400, finished_at=ago, files_deleted_at=ago)
        # Never before its files are.
        waiting = self.order("cancelled", 400, finished_at=ago)
        cleanup.clean()
        self.assertEqual([o.pk for o in Order.objects.all()], [waiting.pk])
        self.assertNotEqual(gone.pk, waiting.pk)
        cleanup.clean()
        self.assertFalse(Order.objects.exists())

    def test_a_failure_is_tried_again(self):
        order = self.order("draft", 4, submitted_at=None)
        self.delete_resources_by_prefix.side_effect = RuntimeError("down")
        with self.assertLogs("merengo.cleanup", "ERROR"):
            self.assertEqual(cleanup.clean(), 0)
        self.assertEqual(order.files.count(), 1)
        self.delete_resources_by_prefix.side_effect = None
        self.assertEqual(cleanup.clean(), 1)

    def test_the_clock_starts_when_the_order_is_finished(self):
        order, _ = Order.start()
        order.status = "delivered"
        order.save()
        self.assertIsNotNone(order.finished_at)
        order.status = "in_progress"
        order.save()
        self.assertIsNone(order.finished_at)


class AdminTests(OrderTestCase):
    def setUp(self):
        super().setUp()
        users = get_user_model().objects
        self.admin = users.create_superuser("admin", password="x")
        self.staff = users.create_user("staff", password="x", is_staff=True)
        self.item, _ = Order.start()
        self.item.name, self.item.status = "Teszt Elek", "new"
        self.item.places = [{"title": "Első randi", "story": "Egy <i>padon</i>\negy parkban"}]
        self.item.figures = [{"kind": "pet", "name": "<u>Bodri", "about": "Fehér mancsok"}]
        self.item.save()
        self.pet = OrderFile.objects.create(
            order=self.item, kind="model", cloud_id="merengo/a/c", name="c.jpg", figure=1
        )
        for place in (None, 1):
            OrderFile.objects.create(
                order=self.item, kind="audio", cloud_id=f"merengo/a/z{place}", name="z.mp3", place=place
            )
        self.file = OrderFile.objects.create(
            order=self.item, kind="memory", cloud_id="merengo/a/b", name="<b>.jpg", format="jpg"
        )
        self.link = reverse("admin:merengo_file", args=[self.file.pk])

    def test_page_lists_the_files(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("admin:merengo_order_change", args=[self.item.pk]), secure=True)
        self.assertContains(page, self.link)
        self.assertContains(page, "&lt;b&gt;.jpg")
        self.assertContains(page, "(&lt;u&gt;Bodri, 0.0 MB)")
        self.assertContains(page, "(Zene, fő helyszín, 0.0 MB)")
        self.assertContains(page, "(Zene, 1. helyszín, 0.0 MB)")
        self.assertContains(page, "<strong>Első randi</strong><br>Egy &lt;i&gt;padon&lt;/i&gt;<br>egy parkban")

    def test_file_opens_for_ten_minutes_and_only_for_the_permitted(self):
        self.assertIn("/login/", self.client.get(self.link, secure=True).headers["Location"])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.link, secure=True).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(self.link, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertIn("api.cloudinary.com", response.headers["Location"])
        self.assertIn("expires_at=", response.headers["Location"])
        self.assertNotIn("top-secret", response.headers["Location"])

    def test_deleting_an_order_deletes_its_files(self):
        self.client.force_login(self.admin)
        url = reverse("admin:merengo_order_delete", args=[self.item.pk])
        self.client.post(url, {"post": "yes"}, secure=True)
        self.assertFalse(Order.objects.exists())
        self.assertEqual(self.delete_resources_by_prefix.call_count, 2)


@override_settings(EMAIL_HOST="smtp.example", QUOTE_NOTIFY_EMAIL="en@pelda.hu")
class NotificationTests(TestCase):
    def setUp(self):
        self.order, _ = Order.start()
        for name in ("name", "email", "occasion", "scene", "card", "places", "letter"):
            setattr(self.order, name, FORM[name])
        self.order.scene_title = FORM["sceneTitle"]
        self.order.price = price_of("2026-12", "egyedi", [], [])
        self.order.status, self.order.submitted_at = "new", timezone.now()
        self.order.save()

    def test_crm_push_and_email_without_the_private_parts(self):
        with mock.patch("crm.push.send") as send:
            announce(self.order, run_async=False)
            announce(self.order, run_async=False)
        deal = CrmRecord.objects.get(collection="deals")
        contact = CrmRecord.objects.get(collection="contacts")
        activity = CrmRecord.objects.get(collection="activities")
        self.assertEqual(deal.data["title"], "Merengő – Valentin-nap – Teszt Elek")
        self.assertEqual(deal.data["contactId"], contact.record_id)
        self.assertEqual(contact.data["tags"], ["Merengő"])
        self.assertIn(f"/merengo?id=mo-{self.order.pk}", activity.data["body"])
        self.assertEqual(send.call_args.args[0]["url"], f"/merengo?id=mo-{self.order.pk}")
        self.assertIn("Fő helyszín: Rózsakert", activity.data["body"])
        self.assertEqual(deal.data["value"], 17_500)
        self.assertIn("Ár: 17\u00a0500 Ft-tól", activity.data["body"])
        self.assertIn("QR-kártya: Házassági évforduló", activity.data["body"])
        self.assertIn("Referenciaként megmutatható: nem", activity.data["body"])
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]["title"], "Új Merengő-rendelés")
        self.assertEqual(mail.outbox[0].reply_to, ["teszt@pelda.hu"])
        for text in (activity.data["body"], mail.outbox[0].body, str(send.call_args)):
            self.assertNotIn(FORM["places"][0]["title"], text)
            self.assertNotIn(FORM["places"][0]["story"], text)
            self.assertNotIn(FORM["sceneTitle"], text)
            self.assertNotIn(FORM["letter"], text)

    def test_places_at_extra_cost(self):
        self.assertIn("További helyszínek: 1\n", summary(self.order))
        self.order.places = FORM["places"] * 4
        self.order.figures = [{"kind": "person"}] * 3 + [{"kind": "pet"}]
        text = summary(self.order)
        self.assertIn("További helyszínek: 4 (ebből 2 felárral)\n", text)
        self.assertIn("Személyek: 3 (ebből 1 felárral)\nKisállatok: 1\n", text)

    def test_known_contact_is_reused(self):
        CrmRecord.objects.create(
            collection="contacts", record_id="c1", data={"id": "c1", "email": "TESZT@pelda.hu"}
        )
        with mock.patch("crm.push.send"):
            announce(self.order, run_async=False)
        self.assertEqual(CrmRecord.objects.get(collection="deals").data["contactId"], "c1")

    def test_one_failing_does_not_stop_the_others(self):
        with (
            mock.patch("merengo.notifications.add_to_crm", side_effect=RuntimeError),
            self.assertLogs("merengo.notifications", "ERROR"),
        ):
            announce(self.order, run_async=False)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(MERENGO_EMAIL_USER="noreply@pelda.hu", MERENGO_EMAIL_PASSWORD="x")
    def test_the_customer_gets_a_confirmation(self):
        self.order.scene_title = "Te & <én>"
        with mock.patch("crm.push.send"):
            announce(self.order, run_async=False)
        letter = mail.outbox[1]
        self.assertEqual((letter.to, letter.from_email), (["teszt@pelda.hu"], "Merengő <noreply@pelda.hu>"))
        self.assertEqual(letter.reply_to, ["info@synelweb.hu"])
        self.assertIn(self.order.number, letter.subject)
        html = letter.alternatives[0][0]
        for text in (letter.body, html):
            self.assertIn("Most még nem kell fizetned.", text)
            self.assertIn("Házassági évforduló", text)
            self.assertIn("17\u00a0500 Ft-tól", text)
            self.assertNotIn(FORM["letter"], text)
            self.assertNotIn(FORM["places"][0]["story"], text)
        self.assertIn("Te & <én>", letter.body)
        self.assertIn("Te &amp; &lt;én&gt;", html)


WITHDRAWAL = {"name": "Teszt Elek", "email": "teszt@pelda.hu", "contract": "M-1012", "note": "<b>Bocsi</b>"}
MAILBOX = {"EMAIL_HOST": "smtp.example", "MERENGO_EMAIL_USER": "noreply@pelda.hu", "MERENGO_EMAIL_PASSWORD": "x"}


class WithdrawalTests(APITestCase):
    def setUp(self):
        cache.clear()
        # The threads would outlive the test's transaction.
        patcher = mock.patch(
            "merengo.views.announce_withdrawal", side_effect=lambda w: announce_withdrawal(w, run_async=False)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("crm.push.send")
        self.push = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **changes):
        return self.client.post(
            "/api/merengo/withdrawals/", {**WITHDRAWAL, **changes}, format="json", secure=True, HTTP_ORIGIN=ORIGIN
        )

    @override_settings(**MAILBOX, QUOTE_NOTIFY_EMAIL="en@pelda.hu")
    def test_saved_with_a_receipt(self):
        order, _ = Order.start()
        Order.objects.filter(pk=order.pk).update(email="TESZT@pelda.hu", submitted_at=timezone.now())
        CrmLink.objects.create(collection="merengo-orders", record_id="deal1", object_id=order.pk)
        response = self.post()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response["Access-Control-Allow-Origin"], ORIGIN)
        self.assertTrue(response.json()["receipt"])
        saved = Withdrawal.objects.get()
        self.assertIsNotNone(saved.receipt_sent_at)
        receipt, notice = mail.outbox
        self.assertEqual((receipt.to, notice.to), (["teszt@pelda.hu"], ["en@pelda.hu"]))
        for text in (receipt.body, receipt.alternatives[0][0]):
            self.assertIn("elállok az alábbi rendelésre kötött szerződéstől", text)
            self.assertIn("M-1012", text)
            self.assertIn(moment(saved.created_at), text)
        self.assertNotIn("<b>Bocsi", receipt.alternatives[0][0])
        self.assertEqual(CrmRecord.objects.get(collection="activities").data["related"]["id"], "deal1")
        self.push.assert_called_once()

    def test_saved_even_if_the_receipt_cannot_be_sent(self):
        self.assertFalse(self.post().json()["receipt"])
        with (
            override_settings(**MAILBOX),
            mock.patch("merengo.emails.EmailMultiAlternatives.send", side_effect=OSError),
            self.assertLogs("merengo.notifications", "ERROR"),
        ):
            self.assertFalse(self.post().json()["receipt"])
        self.assertEqual(Withdrawal.objects.filter(receipt_sent_at=None).count(), 2)

    def test_refused_when_incomplete(self):
        for field in ("name", "email", "contract"):
            self.assertEqual(self.post(**{field: ""}).status_code, 400)
        self.assertFalse(Withdrawal.objects.exists())

    def test_kept_for_five_years(self):
        self.post()
        cleanup.clean()
        self.assertTrue(Withdrawal.objects.exists())
        Withdrawal.objects.update(created_at=timezone.now() - timedelta(days=5 * 365 + 1))
        self.assertEqual(cleanup.clean(), 1)
        self.assertFalse(Withdrawal.objects.exists())

    def test_limited_per_visitor(self):
        codes = [self.post().status_code for _ in range(6)]
        self.assertEqual(codes, [201] * 5 + [429])


@override_settings(CLOUDINARY_STORAGE=ACCOUNT)
class GiftTests(APITestCase):
    def setUp(self):
        self.order, _ = Order.start()
        self.order.status = "in_progress"
        self.order.save()
        self.gift = Gift(order=self.order, slug="m-1007-x7k2", key="K" * 43)
        self.gift.renew()
        self.url = f"/api/merengo/gifts/{self.gift.slug}/unlock/"

    def unlock(self, password):
        return self.client.post(self.url, {"password": password}, format="json", secure=True)

    def test_passwords_are_simple_words_without_accents(self):
        self.assertEqual(len(passwords.WORDS), len(set(passwords.WORDS)))
        # With 30 guesses a day for two years, about one chance in seventy
        self.assertGreater(len(passwords.WORDS), 120)
        for _ in range(50):
            self.assertRegex(passwords.generate(), r"^[a-z]{3,11}-[a-z]{3,11}-[1-9][0-9]$")

    def test_opens_however_it_is_typed(self):
        self.gift.password = "alma-csillag-47"
        self.gift.save()
        for typed in ("alma-csillag-47", " Alma Csillag 47 ", "ALMÁ-csillág47"):
            self.assertEqual(self.unlock(typed).json()["key"], "K" * 43, typed)
        for typed in ("alma-csillag-48", "", None, 47, "a" * 500):
            self.assertEqual(self.unlock(typed).json(), {"code": "wrong_password"}, typed)
        unknown = self.url.replace(self.gift.slug, "alma-222222")
        self.assertEqual(self.client.post(unknown, {"password": "x"}, format="json", secure=True).status_code, 404)

    def test_too_many_wrong_guesses(self):
        for _ in range(Gift.TRIES):
            self.assertEqual(self.unlock("rossz").status_code, 400)
        with self.assertLogs("merengo.gifts", "WARNING"):
            locked = self.unlock(self.gift.password)
        self.assertEqual((locked.status_code, locked.json()["code"]), (429, "too_many_tries"))
        Gift.objects.update(first_wrong_at=timezone.now() - Gift.TRIES_PERIOD)
        self.assertEqual(self.unlock(self.gift.password).status_code, 200)
        self.assertEqual(self.unlock("rossz").status_code, 400)
        self.gift.refresh_from_db()
        self.assertEqual(self.gift.wrong_tries, 1)

    def test_remembered_until_the_password_changes(self):
        ask = lambda value: self.client.post(self.url, {"pass": value}, format="json", secure=True)
        remembered = self.unlock(self.gift.password).json()["pass"]
        self.assertEqual(ask(remembered).json()["key"], "K" * 43)
        for wrong in ("", None, 5, remembered + "x"):
            self.assertEqual(ask(wrong).json(), {"code": "ask_again"})
        self.gift.refresh_from_db()
        self.assertEqual(self.gift.wrong_tries, 0)
        self.gift.renew()
        self.assertEqual(ask(remembered).json(), {"code": "ask_again"})

    def test_closed_unless_paid_for(self):
        Order.objects.update(status="cancelled")
        self.assertEqual(self.unlock(self.gift.password).status_code, 404)

    def test_every_address_fits_on_every_card(self):
        url = f"https://merengo.eu/ajandek/{'w' * 15}"
        blank = cards.draw("nincs ilyen", url)
        for language, longer in (("hu", ""), ("en", ""), ("de", "w")):
            for card in Order.Card.values:
                picture = cards.draw(card, url + longer, language)
                self.assertEqual(picture.size, (1500, 2100))
        self.assertEqual(blank.tobytes(), cards.draw("egyeb", url).tobytes())
        self.assertTrue(cards.pdf(picture).startswith(b"%PDF"))


@override_settings(
    **MAILBOX, MERENGO_BANK_ACCOUNT="11773016-11111018-00000000", MERENGO_BANK_BIC="TESTHUHB", MERENGO_CARD_PAYMENT=True
)
class LanguageTests(TestCase):
    """Whoever ordered in English or German gets every letter in that language."""

    LETTERS = Path(__file__).parent / "templates/merengo/mail"

    def setUp(self):
        ExchangeRate.objects.create(target_currency="EUR", rate="0.002735")
        ExchangeRate.objects.create(target_currency="USD", rate="0.002926")
        get = mock.patch("merengo.emails.requests.get", return_value=mock.Mock(content=b"%PDF"))
        self.get = get.start()
        self.addCleanup(get.stop)

    def order(self, language, **changes):
        order, _ = Order.start()
        price = price_of("2027-01c", "egyedi", [{}] * 4, [{"kind": "person"}] * 3 + [{"kind": "pet"}] * 2)
        fields = {
            "name": "Alex <b>", "email": "alex@pelda.hu", "occasion": "valentin", "scene": "egyedi", "card": "nevnap",
            "scene_music": "satie-gymnopedie", "places": [{"title": "London", "music": "bach-preludium"}],
            "figures": [{"kind": "pet", "name": "Rex"}], "needed_by": date(2027, 2, 14), "status": "delivered",
            "price": price, "final_price": price["total"], "work_days": 3, "early_start": True,
            "paid_at": timezone.now(), "finished_at": timezone.now(),
            "billing": {**BILLING, "taxNumber": "DE123", "country": "Deutschland"},
        }  # fmt: skip
        for name, value in {**fields, "language": language, **changes}.items():
            setattr(order, name, value)
        order.save()
        return order

    def send_all(self, language):
        order = self.order(language)
        emails.send_confirmation(order)
        for early, card in ((True, "https://pay"), (False, "")):
            order.early_start = early
            emails.send_offer(order, "", card)
            emails.send_paid(order)
        emails.send_invoice(order, b"%PDF-1.7")
        emails.send_expiry(order)
        emails.send_extension(order)
        Gift(order=order, slug=f"m-{order.pk}", key="K" * 43).renew()
        emails.send_gift(order)
        emails.send_deleted(order)
        emails.send_deleted(self.order(language, paid_at=None, billing={}))
        emails.send_offer(self.order(language, billing={}, work_days=1))
        emails.send_receipt(Withdrawal.objects.create(**WITHDRAWAL, language=language))
        return mail.outbox

    def test_the_street_is_only_in_the_terms(self):
        for language in ("hu", "en", "de"):
            mail.outbox.clear()
            for letter in self.send_all(language):
                for text in (letter.body, letter.alternatives[0][0]):
                    self.assertIn("9400 Sopron", text)
                    self.assertNotIn("Hajnal", text)

    def test_no_hungarian_is_left(self):
        own = r"Németh Szilveszter|Teszt Elek|Bocsi|Merengő|Fő tér|nevnap|nonap|valentin|anyaknapja"
        for language in ("en", "de"):
            mail.outbox.clear()
            letters = self.send_all(language)
            self.assertEqual(len(letters), 13)
            for letter in letters:
                for text in (letter.subject, letter.body, letter.alternatives[0][0]):
                    self.assertNotRegex(re.sub(own, "", text), r"[őűŐŰ]|\b(és|vagy|nem|egy|hogy|számla|fizet\w*)\b")
                    self.assertNotIn("{", re.sub(r"<style>.*?</style>", "", text, flags=re.S))
                html = letter.alternatives[0][0]
                self.assertIn(f'<html lang="{language}">', html)
                self.assertIn(f'href="https://merengo.eu/{language}"', html)
                self.assertNotIn("Alex <b>", html)

    def test_every_text_is_translated_with_its_variables(self):
        used = set()
        for file in self.LETTERS.iterdir():
            used |= set(re.findall(r"{% t %}(.*?){% endt %}", file.read_text("utf-8"), re.S))
        for language in ("en", "de"):
            translated = texts(language)
            self.assertLessEqual(used, set(translated))
            self.assertEqual(set(translated), set(texts("en")))
            for key, text in translated.items():
                parts = r"{{.*?}}|{\w+}|<.*?>"
                self.assertCountEqual(re.findall(parts, key), re.findall(parts, text), key)

    def test_every_choice_is_translated(self):
        labels = [*Order.Occasion.labels, *Order.Card.labels]
        labels += [scene.label for scene in Order.Scene if scene != Order.Scene.CUSTOM]
        for language in ("en", "de"):
            for label in labels:
                self.assertTrue(translate(language, label))

    def test_the_price_the_transfer_and_the_dates(self):
        order = self.order("de")
        emails.send_offer(order)
        body = mail.outbox[0].body
        self.assertIn(f"{forints(order.final_price)} (≈ 89 €)", body)
        self.assertIn("IBAN: HU42 1177 3016 1111 1018 0000 0000", body)
        self.assertIn("BIC: TESTHUHB", body)
        self.assertIn("2 weitere Schauplätze", body)
        self.assertIn("1 weitere Person", body)
        self.assertIn("innerhalb von 3 Arbeitstagen", body)
        self.assertEqual(day(date(2027, 3, 1), "de"), "1. März 2027")
        self.assertEqual(day(date(2027, 3, 1), "en"), "1 March 2027")
        emails.send_offer(self.order("hu"))
        self.assertIn("Számlaszám: 11773016-11111018-00000000", mail.outbox[1].body)
        self.assertNotRegex(mail.outbox[1].body, "≈|BIC")

    def test_the_work_starts_with_the_payment_either_way(self):
        for early in (True, False):
            order = self.order("hu", early_start=early)
            self.assertEqual(emails.ready(order), "a fizetés beérkezése után 3 munkanapon belül")
            emails.send_offer(order)
            emails.send_paid(order)
        for letter in mail.outbox:
            for text in (letter.body, letter.alternatives[0][0]):
                self.assertIn("nekikezdünk", text)
                self.assertNotIn("letelte", text)
                self.assertIn("A Merengő csapata", text)

    def test_the_terms_come_translated_and_in_hungarian(self):
        emails.send_paid(self.order("en"))
        names = [attachment[0] for attachment in mail.outbox[0].attachments]
        self.assertEqual(names, ["merengo-terms.pdf", "merengo-aszf.pdf"])
        self.assertEqual(self.get.call_args_list[0].args[0], "https://merengo.eu/aszf-en.pdf")

    def test_they_pay_in_their_language_too(self):
        payment = card.ask(self.order("en"))
        self.assertTrue(sources.link(payment).startswith("https://merengo.eu/en/payment?id="))
        self.assertEqual(sources.source_of(payment).language(payment), "en")
        self.assertIn("3D keepsake (M-", payment.title)

    def test_we_are_told_the_language_in_hungarian(self):
        self.assertIn("Nyelv: német", summary(self.order("de")))
