import json

import cloudinary
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from blog.models import Article
from certificates.models import Certificate
from core.models import News, NewsParagraph, Package, Project, ProjectImage, Review
from quotes.models import QuoteRequest
from sitecheck.models import SiteCheck

from .models import CrmLink, CrmRecord
from .quotes import import_pending_quotes

NOW = "2026-11-01T10:00:00Z"


def base(record_id, **fields):
    record = {
        "id": record_id,
        "createdAt": NOW,
        "updatedAt": NOW,
        "custom": {},
        "status": "published",
        "publishedAt": NOW,
        "slug": "",
        "sortOrder": 0,
        "featured": False,
        "images": [],
        "seoTitle": "",
        "seoDescription": "",
    }
    record.update(fields)
    return record


@override_settings(SECURE_SSL_REDIRECT=False, CRM_QUOTE_STAGE="lead", CRM_QUOTE_TAG="Weboldal")
class CrmApiTestCase(TestCase):
    def setUp(self):
        cache.clear()  # sign-in throttle
        # Image URLs are built with the Cloudinary cloud name; without a
        # CLOUDINARY_URL (local runs with SKIP_CLOUDINARY_CHECK) use a fake one.
        config = cloudinary.config()
        if not getattr(config, "cloud_name", None):
            patcher = mock.patch.object(config, "cloud_name", "test-cloud", create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        users = get_user_model()
        self.staff = users.objects.create_user("admin", password="titok-12345", is_staff=True)
        self.client = Client(enforce_csrf_checks=True)

    def csrf(self):
        return self.client.get("/crm-api/auth/me/").json()["csrfToken"]

    def sign_in(self, username="admin", password="titok-12345"):
        token = self.csrf()
        return self.client.post(
            "/crm-api/auth/login/",
            data=json.dumps({"username": username, "password": password}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

    def sync(self, *changes):
        response = self.client.post(
            "/crm-api/sync/",
            data=json.dumps({"changes": list(changes)}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def upsert(self, collection, record):
        return self.sync({"op": "upsert", "collection": collection, "id": record["id"], "record": record})

    def load(self):
        response = self.client.get("/crm-api/data/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["collections"]


class AuthTests(CrmApiTestCase):
    def test_signed_out_session_has_csrf_token(self):
        payload = self.client.get("/crm-api/auth/me/").json()
        self.assertFalse(payload["authenticated"])
        self.assertTrue(payload["csrfToken"])

    def test_staff_signs_in_with_the_admin_password(self):
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["username"], "admin")
        self.assertTrue(self.client.get("/crm-api/auth/me/").json()["authenticated"])

    def test_wrong_password_and_non_staff_are_rejected(self):
        self.assertEqual(self.sign_in(password="rossz").status_code, 400)
        get_user_model().objects.create_user("vendeg", password="titok-12345")
        self.assertEqual(self.sign_in("vendeg").status_code, 400)

    def test_sign_in_needs_the_csrf_token(self):
        self.client.get("/crm-api/auth/me/")
        response = self.client.post(
            "/crm-api/auth/login/",
            data=json.dumps({"username": "admin", "password": "titok-12345"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_data_needs_sign_in(self):
        self.assertEqual(self.client.get("/crm-api/data/").status_code, 401)

    def test_sign_out(self):
        self.sign_in()
        token = self.client.cookies["csrftoken"].value
        self.client.post("/crm-api/auth/logout/", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(self.client.get("/crm-api/data/").status_code, 401)


class GenericCollectionTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_upsert_load_delete(self):
        contact = {"id": "c1", "firstName": "Péter", "lastName": "Kovács", "email": "p@example.hu"}
        [result] = self.upsert("contacts", contact)
        self.assertEqual({k: result[k] for k in ("collection", "id", "ok")}, {"collection": "contacts", "id": "c1", "ok": True})
        self.assertEqual(self.load()["contacts"], [contact])
        contact["firstName"] = "Pál"
        self.upsert("contacts", contact)
        self.assertEqual(self.load()["contacts"][0]["firstName"], "Pál")
        self.sync({"op": "delete", "collection": "contacts", "id": "c1"})
        self.assertEqual(self.load()["contacts"], [])

    def test_unknown_addon_collections_are_kept_too(self):
        self.upsert("addon:x:items", {"id": "a", "n": 1})
        self.assertEqual(self.load()["addon:x:items"], [{"id": "a", "n": 1}])

    def test_invalid_change_is_reported_not_stored(self):
        results = self.sync({"op": "upsert", "collection": "../x", "id": "a", "record": {"id": "a"}})
        self.assertFalse(results[0]["ok"])
        self.assertFalse(CrmRecord.objects.exists())


class PackageTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def record(self, **fields):
        record = base(
            "new-1",
            title="Weboldal-készítés",
            titleI18n={"en": "Website", "de": ""},
            slug="weboldal-keszites",
            slugI18n={"en": "website", "de": ""},
            description={"hu": "Leírás", "en": "Description", "de": ""},
            category="website",
            price=199000,
            discountedPrice=None,
            isDiscounted=False,
            monthlyPrice=None,
            tags=["seo", "pwa"],
            sortOrder=3,
            images=[{"id": "i1", "url": "https://res.cloudinary.com/x/image/upload/v1/a.webp", "alt": "Kép", "caption": ""}],
        )
        record.update(fields)
        return record

    def test_created_like_the_admin_did(self):
        results = self.upsert("addon:packages:items", self.record())
        self.assertTrue(results[0]["ok"], results)
        package = Package.objects.get()
        self.assertEqual(package.name, "Weboldal-készítés")
        self.assertEqual(package.tags, "seo, pwa")
        self.assertEqual(str(package.price), "199000.00")
        payload = json.loads(package.description)
        self.assertEqual(payload["title"], {"hu": "Weboldal-készítés", "en": "Website", "de": "Weboldal-készítés"})
        self.assertEqual(payload["slug"]["de"], "weboldal-keszites")
        self.assertEqual(payload["description"]["en"], "Description")
        self.assertIs(payload["isActive"], True)
        self.assertEqual(payload["order"], 3)

        loaded = self.load()["addon:packages:items"][0]
        self.assertEqual(loaded["id"], "new-1")
        self.assertEqual(loaded["titleI18n"], {"en": "Website", "de": ""})
        self.assertEqual(loaded["images"][0]["alt"], "Kép")
        self.assertEqual(loaded["sortOrder"], 3)

        # The public API keeps its shape.
        public = self.client.get("/api/services/").json()[0]
        self.assertEqual(public["title"]["en"], "Website")
        self.assertTrue(public["isActive"])

    def test_draft_is_inactive_and_delete_removes_the_row(self):
        self.upsert("addon:packages:items", self.record(status="draft"))
        self.assertIs(json.loads(Package.objects.get().description)["isActive"], False)
        self.sync({"op": "delete", "collection": "addon:packages:items", "id": "new-1"})
        self.assertFalse(Package.objects.exists())
        self.assertFalse(CrmLink.objects.exists())

    def test_existing_rows_get_stable_ids(self):
        Package.objects.create(name="Régi", description="Régi szöveg")
        first = self.load()["addon:packages:items"][0]
        self.assertTrue(first["id"].startswith("pkg-"))
        self.assertEqual(first["description"]["hu"], "Régi szöveg")
        self.assertEqual(self.load()["addon:packages:items"][0]["id"], first["id"])

    def test_the_sites_slug_is_kept(self):
        # The model slug comes from the name, the site uses the payload's.
        Package.objects.create(
            name="Weboldal-készítés",
            description=json.dumps({"slug": {"hu": "weboldal", "en": "website", "de": "website"}, "isActive": True}),
        )
        record = self.load()["addon:packages:items"][0]
        self.assertEqual(record["slug"], "weboldal")
        self.assertEqual(record["slugI18n"], {"en": "website", "de": "website"})
        self.upsert("addon:packages:items", record)
        package = Package.objects.get()
        self.assertEqual(json.loads(package.description)["slug"], {"hu": "weboldal", "en": "website", "de": "website"})
        self.assertEqual(package.slug, "weboldal")

    def test_validation_error_is_reported(self):
        Package.objects.create(name="Weboldal-készítés", description="x")
        results = self.upsert("addon:packages:items", self.record())
        self.assertFalse(results[0]["ok"])
        self.assertIn("foglalt", results[0]["error"])

    def test_local_images_are_rejected(self):
        record = self.record(images=[{"id": "i", "url": "data:image/png;base64,AAA"}])
        self.assertIn("Cloudinary", self.upsert("addon:packages:items", record)[0]["error"])


class ArticleTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def record(self, **fields):
        record = base(
            "a1",
            title="Első poszt",
            titleI18n={"en": "", "de": ""},
            excerpt={"hu": "Rövid", "en": "", "de": ""},
            body={"hu": "## Alcím\n\nSzöveg", "en": "", "de": ""},
            category="professional",
            slug="elso-poszt",
        )
        record.update(fields)
        return record

    def test_draft_is_hidden_on_the_site(self):
        self.assertTrue(self.upsert("addon:articles:items", self.record(status="draft"))[0]["ok"])
        self.assertFalse(Article.objects.get().is_published)
        self.assertEqual(self.client.get("/blog/blogposts/").json(), [])
        self.assertEqual(self.client.get("/blog/blogposts/elso-poszt/").status_code, 404)
        self.upsert("addon:articles:items", self.record())
        self.assertEqual(len(self.client.get("/blog/blogposts/").json()), 1)

    def test_half_translation_is_rejected(self):
        record = self.record(titleI18n={"en": "First post", "de": ""})
        self.assertIn("angol", self.upsert("addon:articles:items", record)[0]["error"])

    def test_round_trip(self):
        self.upsert("addon:articles:items", self.record())
        loaded = self.load()["addon:articles:items"][0]
        self.assertEqual(loaded["body"]["hu"], "## Alcím\n\nSzöveg")
        self.assertEqual(loaded["publishedAt"], NOW)
        self.assertEqual(loaded["status"], "published")

    def test_images_in_the_text_are_kept_after_the_cover(self):
        images = [
            {"id": "c", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/cover.webp", "publicId": "blog/cover", "alt": "Borító", "caption": ""},
            {"id": "b1", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/menu.webp", "publicId": "blog/menu", "alt": "Mobilmenü", "caption": ""},
            {"id": "b2", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/form.webp", "publicId": "blog/form", "alt": "", "caption": ""},
        ]
        body = "Bevezető\n\n![Mobilmenü](https://res.cloudinary.com/x/image/upload/v1/blog/menu.webp)\n\n## Alcím"
        record = self.record(images=images, body={"hu": body, "en": "", "de": ""})
        self.assertTrue(self.upsert("addon:articles:items", record)[0]["ok"])
        self.assertEqual(str(Article.objects.get().preview_image), "blog/cover")
        loaded = self.load()["addon:articles:items"][0]
        self.assertEqual([img["id"] for img in loaded["images"]], ["c", "b1", "b2"])
        self.assertEqual([img["role"] for img in loaded["images"]], ["cover", "inline", "inline"])
        self.assertEqual(loaded["images"][1]["alt"], "Mobilmenü")
        self.assertIn("blog/menu.webp", loaded["body"]["hu"])

    def test_the_cover_is_the_image_marked_cover_and_text_images_alone_set_none(self):
        cover = {"id": "c", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/cover.webp", "publicId": "blog/cover", "role": "cover"}
        inline = {"id": "i", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/in.webp", "publicId": "blog/in", "role": "inline"}
        self.assertTrue(self.upsert("addon:articles:items", self.record(images=[inline, cover]))[0]["ok"])
        self.assertEqual(str(Article.objects.get().preview_image), "blog/cover")
        loaded = self.load()["addon:articles:items"][0]
        self.assertEqual([(img["id"], img["role"]) for img in loaded["images"]], [("c", "cover"), ("i", "inline")])

        # Only text images: no cover on the site, and they all stay text images.
        self.upsert("addon:articles:items", self.record(images=[inline]))
        self.assertFalse(Article.objects.get().preview_image)
        loaded = self.load()["addon:articles:items"][0]
        self.assertEqual([(img["id"], img["role"]) for img in loaded["images"]], [("i", "inline")])

    def test_a_text_image_must_be_on_cloudinary(self):
        images = [
            {"id": "c", "url": "https://res.cloudinary.com/x/image/upload/v1/blog/cover.webp", "publicId": "blog/cover"},
            {"id": "l", "url": "data:image/png;base64,AAA"},
        ]
        self.assertIn("Cloudinary", self.upsert("addon:articles:items", self.record(images=images))[0]["error"])


class ProjectTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def record(self, **fields):
        record = base(
            "p1",
            title="Bisztró 52",
            slug="bisztro-52",
            projectType="Weboldal",
            description={"hu": "Étterem oldala", "en": "Restaurant site", "de": ""},
            details={"hu": "## Feladat\n\nÚj **weboldal**.", "en": "", "de": ""},
            stack=["react", "django"],
            liveUrl="https://bisztro52.hu",
            ownProject=False,
            previewVideo="",
            sortOrder=1,
            images=[
                {"id": "a", "url": "https://res.cloudinary.com/x/image/upload/v1/p/cover.webp", "publicId": "p/cover", "alt": "Borító", "caption": ""},
                {"id": "b", "url": "https://res.cloudinary.com/x/image/upload/v1/p/2.webp", "publicId": "p/2", "alt": "", "caption": ""},
            ],
        )
        for prefix in ("lhMobile", "lhDesktop"):
            for suffix in ("Performance", "Accessibility", "BestPractices", "Seo"):
                record[f"{prefix}{suffix}"] = 98
        record.update(fields)
        return record

    def test_created_like_the_admin_did(self):
        results = self.upsert("addon:portfolio:items", self.record())
        self.assertTrue(results[0]["ok"], results)
        project = Project.objects.get()
        payload = json.loads(project.description)
        self.assertEqual(payload["stack"], [{"name": "React", "logo": "react"}, {"name": "Django", "logo": "django"}])
        self.assertEqual(payload["lighthouseMobile"][0], {"label": "performance", "value": 98})
        self.assertEqual(payload["order"], 1)
        self.assertEqual(project.preview_image.public_id, "p/cover")
        self.assertEqual([i.image.public_id for i in project.extra_images.all()], ["p/2"])

        loaded = self.load()["addon:portfolio:items"][0]
        self.assertEqual([i["publicId"] for i in loaded["images"]], ["p/cover", "p/2"])
        self.assertEqual(loaded["images"][0]["alt"], "Borító")
        self.assertEqual(loaded["description"]["en"], "Restaurant site")

        self.assertEqual(loaded["details"]["hu"], "## Feladat\n\nÚj **weboldal**.")

        public = self.client.get("/api/projects/").json()[0]
        self.assertEqual(public["name"], "Bisztró 52")
        self.assertEqual(public["slug"], "bisztro-52")
        self.assertEqual(public["details"], {"hu": "## Feladat\n\nÚj **weboldal**.", "en": "", "de": ""})

    def test_unordered_project_stays_unordered(self):
        project = Project.objects.create(name="Régi", slug="regi", project_type="Web", description="")
        record = self.load()["addon:portfolio:items"][0]
        self.assertGreater(record["sortOrder"], 1000)
        self.upsert("addon:portfolio:items", record)
        project.refresh_from_db()
        self.assertIsNone(json.loads(project.description)["order"])

    def test_stack_is_required(self):
        self.assertIn("Stack", self.upsert("addon:portfolio:items", self.record(stack=[]))[0]["error"])


class OtherContentTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_certificate(self):
        record = base(
            "c1",
            title="Google Ads Search",
            issuer="Google Skillshop",
            category="marketing",
            kind="exam",
            issuedOn="2026-01-15",
            expiresOn=None,
            hours=None,
            credentialUrl="https://skillshop.example/c/1",
            credentialId="",
            skills=["Search Ads"],
            sortOrder=2,
        )
        self.assertTrue(self.upsert("addon:certificates:items", record)[0]["ok"])
        cert = Certificate.objects.get(title="Google Ads Search")
        self.assertEqual(cert.order, 2)
        self.assertTrue(cert.is_active)
        record.pop("issuedOn")
        self.assertIn("Kiállítás", self.upsert("addon:certificates:items", record)[0]["error"])

    @mock.patch("crm.views.trigger_vercel_deploy")
    def test_review_moderation_rebuilds_the_site(self, deploy):
        review = Review.objects.create(name="Anna", rating=5, comment="Szuper")
        record = self.load()["addon:reviews:items"][0]
        self.assertEqual(record["status"], "draft")
        record["status"] = "published"
        with self.captureOnCommitCallbacks(execute=True):
            self.upsert("addon:reviews:items", record)
        review.refresh_from_db()
        self.assertTrue(review.is_approved)
        deploy.assert_called()

    def test_news_paragraphs(self):
        record = base("n1", title="Hír", body="Első bekezdés.\n\nMásodik bekezdés.")
        self.upsert("addon:news:items", record)
        news = News.objects.get()
        self.assertEqual([p.text for p in news.paragraphs.all()], ["Első bekezdés.", "Második bekezdés."])
        record["status"] = "draft"
        self.upsert("addon:news:items", record)
        self.assertEqual(self.load()["addon:news:items"][0]["status"], "draft")


class SiteCheckTests(CrmApiTestCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_checks_are_listed_newest_first_and_cannot_be_edited(self):
        old = SiteCheck.objects.create(url="https://www.regi.hu/", strategy="desktop", performance=50)
        new = SiteCheck.objects.create(
            url="https://saratermal.hu/", strategy="mobile", performance=84, accessibility=90,
            best_practices=96, seo=91,
        )
        [first, second] = self.load()["addon:sitechecks:items"]
        self.assertEqual(first["id"], f"chk-{new.pk}")
        self.assertEqual(
            (first["host"], first["strategy"], first["scores"]["seo"]), ("saratermal.hu", "mobile", 91)
        )
        self.assertEqual((second["host"], second["id"]), ("regi.hu", f"chk-{old.pk}"))

        [result] = self.upsert("addon:sitechecks:items", {**first, "host": "mas.hu"})
        self.assertFalse(result["ok"])
        self.assertIn("nem szerkeszthetők", result["error"])
        self.assertEqual(SiteCheck.objects.get(pk=new.pk).url, "https://saratermal.hu/")

        self.sync({"op": "delete", "collection": "addon:sitechecks:items", "id": first["id"]})
        self.assertFalse(SiteCheck.objects.filter(pk=new.pk).exists())

    def test_only_the_recent_ones(self):
        from .mappers import SiteCheckHandler

        with mock.patch.object(SiteCheckHandler, "LIMIT", 2):
            for n in range(3):
                SiteCheck.objects.create(url=f"https://o{n}.hu/", strategy="mobile")
            hosts = [r["host"] for r in self.load()["addon:sitechecks:items"]]
        self.assertEqual(hosts, ["o2.hu", "o1.hu"])


class QuoteImportTests(CrmApiTestCase):
    def quote(self, **fields):
        return QuoteRequest.objects.create(
            **{
                "mode": "simple",
                "service": "website",
                "service_name": "Weboldal",
                "name": "Kovács Péter",
                "email": "peter@example.hu",
                "message": "Szeretnék egy weboldalt.",
                "consent": True,
                **fields,
            }
        )

    def test_quote_becomes_contact_deal_and_activity(self):
        with self.captureOnCommitCallbacks(execute=True):
            quote = self.quote(budget="200k_400k")
        contact = CrmRecord.objects.get(collection="contacts").data
        self.assertEqual((contact["lastName"], contact["firstName"]), ("Kovács", "Péter"))
        self.assertEqual(contact["tags"], ["Weboldal"])
        deal = CrmRecord.objects.get(collection="deals").data
        self.assertEqual(deal["stageId"], "lead")
        self.assertEqual(deal["contactId"], contact["id"])
        self.assertEqual(deal["title"], "Weboldal – Kovács Péter")
        self.assertEqual(deal["custom"]["quoteRequest"], quote.pk)
        self.assertEqual(deal["custom"]["budget"], "200 000 – 400 000 Ft")
        activity = CrmRecord.objects.get(collection="activities").data
        self.assertEqual(activity["related"], {"type": "deal", "id": deal["id"]})
        self.assertIn("Szeretnék egy weboldalt.", activity["body"])

    def test_same_email_reuses_the_contact_and_import_is_idempotent(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.quote()
            self.quote(email="PETER@example.hu", message="Még egy kérés")
        import_pending_quotes()
        self.assertEqual(CrmRecord.objects.filter(collection="contacts").count(), 1)
        self.assertEqual(CrmRecord.objects.filter(collection="deals").count(), 2)

    def test_older_quotes_are_imported_on_load(self):
        with mock.patch("crm.signals.import_quote"):
            with self.captureOnCommitCallbacks(execute=True):
                self.quote()
        self.assertFalse(CrmRecord.objects.exists())
        self.sign_in()
        self.assertEqual(len(self.load()["deals"]), 1)


@override_settings(
    CLOUDINARY_STORAGE={"CLOUD_NAME": "synel", "API_KEY": "123", "API_SECRET": "titok"},
    CRM_MEDIA_FOLDER="synelweb",
)
class UploadSignatureTests(CrmApiTestCase):
    def sign(self, folder):
        return self.client.post(
            "/crm-api/media/sign/",
            data=json.dumps({"folder": folder}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def test_signed_in_staff_gets_a_valid_signature(self):
        from cloudinary.utils import api_sign_request

        self.sign_in()
        payload = self.sign("synelweb/portfolio/bisztro-52").json()
        self.assertEqual(payload["cloudName"], "synel")
        self.assertEqual(payload["apiKey"], "123")
        params = payload["params"]
        self.assertEqual(params["folder"], "synelweb/portfolio/bisztro-52")
        self.assertIn("webp", params["allowed_formats"])
        self.assertEqual(payload["signature"], api_sign_request(params, "titok"))

    def test_folder_stays_under_the_crm_folder(self):
        self.sign_in()
        self.assertEqual(self.sign("masik/mappa").json()["params"]["folder"], "synelweb/masik/mappa")
        self.assertEqual(self.sign("../titkos").json()["params"]["folder"], "synelweb")
        self.assertEqual(self.sign("").json()["params"]["folder"], "synelweb")

    def test_needs_sign_in(self):
        self.client.get("/crm-api/auth/me/")
        self.assertEqual(self.sign("synelweb").status_code, 401)


@override_settings(
    CLOUDINARY_STORAGE={"CLOUD_NAME": "synel", "API_KEY": "123", "API_SECRET": "titok"},
    CRM_MEDIA_FOLDER="synelweb",
)
class DocumentTests(CrmApiTestCase):
    def post(self, path, payload):
        return self.client.post(
            path,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value,
        )

    def test_document_upload_is_private(self):
        from cloudinary.utils import api_sign_request

        self.sign_in()
        payload = self.post("/crm-api/media/sign/", {"folder": "synelweb/contracts/x", "kind": "document"}).json()
        self.assertEqual(payload["resourceType"], "raw")
        self.assertEqual(payload["params"]["type"], "authenticated")
        self.assertEqual(payload["params"]["folder"], "synelweb/contracts/x")
        self.assertEqual(payload["signature"], api_sign_request(payload["params"], "titok"))

    def test_short_lived_download_link(self):
        self.sign_in()
        response = self.post("/crm-api/media/document-url/", {"publicId": "synelweb/contracts/x/szerzodes.pdf"})
        self.assertEqual(response.status_code, 200)
        url = response.json()["url"]
        self.assertIn("api.cloudinary.com/v1_1/synel/raw/download", url)
        self.assertIn("type=authenticated", url)
        self.assertIn("expires_at=", url)

    def test_only_crm_documents(self):
        self.sign_in()
        for public_id in ("masik/szerzodes.pdf", "synelweb/../x.pdf", "", None):
            self.assertEqual(
                self.post("/crm-api/media/document-url/", {"publicId": public_id}).status_code, 400, public_id
            )

    def test_needs_sign_in(self):
        self.client.get("/crm-api/auth/me/")
        self.assertEqual(
            self.post("/crm-api/media/document-url/", {"publicId": "synelweb/contracts/x.pdf"}).status_code, 401
        )
