"""The site's content tables as CRM collections.

Each handler reads a row into the record shape of the matching CRM add-on
(synelweb-crm: modules/synelweb-*) and writes it back the way the Django
admin did, so the public API and the site see exactly what they used to.
"""

import hashlib
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from cloudinary import CloudinaryResource
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.text import slugify

from blog.admin import extract_public_id
from blog.models import Article
from certificates.models import Certificate
from core.models import News, NewsParagraph, Package, Project, ProjectImage, Review
from merengo.models import Order
from sitecheck.models import SiteCheck

from .handlers import (
    MappedHandler,
    RecordError,
    choice,
    is_published,
    iso,
    localized,
    number,
    parse_iso,
    sort_order,
    string_list,
    text,
)
from .models import CrmLink

LANGS = ("hu", "en", "de")


def parse_payload(raw):
    raw = (raw or "").strip()
    if not raw.startswith("{"):
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def decimal(record, key, label, max_digits=10, places=2):
    value = number(record, key, label=label, minimum=0, maximum=10 ** (max_digits - places) - 1)
    if value is None:
        return None
    try:
        return Decimal(str(value)).quantize(Decimal(1).scaleb(-places))
    except InvalidOperation as exc:
        raise RecordError(f"{label}: érvénytelen szám") from exc


def money(value):
    return float(value) if value is not None else None


def unique(model, field, value, obj, label):
    clash = model.objects.filter(**{field: value})
    if obj.pk:
        clash = clash.exclude(pk=obj.pk)
    if clash.exists():
        raise RecordError(f"{label}: már foglalt ({value})")


# ─── images ──────────────────────────────────────────────────────────────


def cloudinary_url(public_id, resource_type="image"):
    return CloudinaryResource(public_id, resource_type=resource_type).build_url(secure=True)


def field_public_id(value):
    """The public id of a CloudinaryField value ('' when empty)."""
    if not value:
        return ""
    return getattr(value, "public_id", None) or str(value)


def image_records(current, saved):
    """The CRM images for the row's current images.

    `current` is a list of (url, public_id); `saved` the images the CRM sent
    last time (with alt text, caption, id). An image keeps its CRM extras as
    long as it is still the same image.
    """
    saved = [img for img in (saved or []) if isinstance(img, dict)]
    out = []
    for url, public_id in current:
        match = next(
            (
                img
                for img in saved
                if (public_id and img.get("publicId") == public_id) or img.get("url") == url
            ),
            None,
        )
        if match:
            out.append({**match, "url": url, "publicId": public_id or match.get("publicId")})
        else:
            digest = hashlib.sha1((public_id or url).encode()).hexdigest()[:12]
            out.append({"id": f"img-{digest}", "url": url, "alt": "", "caption": "", "publicId": public_id or None})
    return out


def record_images(record):
    images = record.get("images")
    return [img for img in images if isinstance(img, dict) and img.get("url")] if isinstance(images, list) else []


def image_public_id(image):
    """A Cloudinary public id for an image the CRM sent."""
    public_id = image.get("publicId")
    if isinstance(public_id, str) and public_id:
        return public_id
    url = image.get("url") or ""
    if url.startswith("data:"):
        raise RecordError("A képet Cloudinary-re kell feltölteni (a CRM-ben nincs beállítva a Cloudinary).")
    found = extract_public_id(url)
    if not found:
        raise RecordError(f"Csak Cloudinary-kép használható: {url[:80]}")
    return found


def image_url(image, max_length=500):
    url = image.get("url") or ""
    if url.startswith("data:"):
        raise RecordError("A képet Cloudinary-re kell feltölteni (a CRM-ben nincs beállítva a Cloudinary).")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or len(url) > max_length:
        raise RecordError(f"Érvénytelen kép-URL: {url[:80]}")
    return url


class ContentHandler(MappedHandler):
    extra_keys = MappedHandler.extra_keys + ("images",)


# ─── services (Package) ──────────────────────────────────────────────────


def _translation(hu, value):
    """An en/de value the admin filled with the Hungarian one is shown empty."""
    value = (value or "").strip()
    return "" if value == hu else value


class PackageHandler(ContentHandler):
    model = Package
    prefix = "pkg-"

    def queryset(self):
        return Package.objects.order_by("id")

    def to_record(self, obj, extra):
        payload = parse_payload(obj.description) or {}
        title = payload.get("title") if isinstance(payload.get("title"), dict) else {}
        slug = payload.get("slug") if isinstance(payload.get("slug"), dict) else {}
        description = payload.get("description")
        if not isinstance(description, dict):
            description = {"hu": obj.description if not payload else ""}
        hu_title = (title.get("hu") or obj.name or "").strip()
        # The site reads the per-language slugs from the payload; the model's
        # own slug is only the fallback (as in PackageSerializer.get_slug).
        hu_slug = (slug.get("hu") or obj.slug or "").strip()
        active = payload.get("isActive") if isinstance(payload.get("isActive"), bool) else True
        return {
            "title": hu_title,
            "titleI18n": {lang: _translation(hu_title, title.get(lang)) for lang in ("en", "de")},
            "slug": hu_slug,
            "slugI18n": {lang: _translation(hu_slug, slug.get(lang)) for lang in ("en", "de")},
            "description": {lang: (description.get(lang) or "").strip() for lang in LANGS},
            "category": obj.category,
            "price": money(obj.price),
            "discountedPrice": money(obj.discounted_price),
            "isDiscounted": obj.is_discounted,
            "monthlyPrice": money(obj.monthly_price),
            "tags": obj.tags_list,
            "status": "published" if active else "draft",
            "publishedAt": iso(obj.created_at) if active else None,
            "sortOrder": payload.get("order") if isinstance(payload.get("order"), int) else obj.id,
            "images": image_records(
                [(obj.preview_image_url, None)] if obj.preview_image_url else [], extra.get("images")
            ),
        }

    def apply(self, obj, record):
        name = text(record, "title", 100, required=True, label="Név")
        unique(Package, "name", name, obj, "Név")
        slug = text(record, "slug", 120) or slugify(name)[:110]
        if slug:
            unique(Package, "slug", slug, obj, "URL")
        titles = localized(record, "titleI18n", ("en", "de"))
        slugs = localized(record, "slugI18n", ("en", "de"))
        tags = ", ".join(string_list(record, "tags"))
        if len(tags) > 255:
            raise RecordError("Címkék: legfeljebb 255 karakter")
        images = record_images(record)

        obj.name = name
        obj.slug = slug
        obj.category = choice(record, "category", Package.Category.choices, Package.Category.WEBSITE, "Kategória")
        obj.price = decimal(record, "price", "Ár")
        obj.discounted_price = decimal(record, "discountedPrice", "Akciós ár")
        obj.monthly_price = decimal(record, "monthlyPrice", "Havi díj")
        obj.is_discounted = record.get("isDiscounted") is True
        obj.tags = tags
        obj.preview_image_url = image_url(images[0]) if images else ""
        obj.description = json.dumps(
            {
                "title": {"hu": name, **{lang: titles[lang] or name for lang in ("en", "de")}},
                "slug": {"hu": slug, **{lang: slugs[lang] or slug for lang in ("en", "de")}},
                "description": localized(record, "description"),
                "isActive": is_published(record),
                "order": sort_order(record, obj.id or 0),
            },
            ensure_ascii=False,
        )
        obj.save()


# ─── projects (Project + ProjectImage) ───────────────────────────────────

STACK = {
    "react": "React",
    "tailwind": "TailwindCSS",
    "typescript": "TypeScript",
    "python": "Python",
    "django": "Django",
    "postgresql": "PostgreSQL",
}
LIGHTHOUSE = (
    ("performance", "Performance"),
    ("accessibility", "Accessibility"),
    ("bestPractices", "BestPractices"),
    ("seo", "Seo"),
)
# Projects without a manual order sort after the ordered ones, newest first
# (as on the site). In the CRM they get a sort order from this base upwards.
AUTO_ORDER_BASE = 1_000_000


class ProjectHandler(ContentHandler):
    model = Project
    prefix = "prj-"

    def queryset(self):
        return Project.objects.prefetch_related("extra_images").order_by("-id")

    def _lighthouse(self, value, prefix):
        scores = {label: 100 for label, _ in LIGHTHOUSE}
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and item.get("label") in scores and isinstance(item.get("value"), int):
                    scores[item["label"]] = item["value"]
        return {f"{prefix}{suffix}": scores[label] for label, suffix in LIGHTHOUSE}

    def to_record(self, obj, extra):
        payload = parse_payload(obj.description) or {}
        description = payload.get("description")
        if not isinstance(description, dict):
            description = {"hu": obj.description if not payload else ""}
        # The long, Markdown-formatted text of the project's own page.
        details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
        stack = payload.get("stack") if isinstance(payload.get("stack"), list) else None
        logos = [s.get("logo") for s in stack if isinstance(s, dict)] if stack is not None else list(STACK)
        active = payload.get("isActive") if isinstance(payload.get("isActive"), bool) else True
        order = payload.get("order")
        current = []
        if obj.preview_image:
            current.append((cloudinary_url(field_public_id(obj.preview_image)), field_public_id(obj.preview_image)))
        for image in obj.extra_images.all():
            if image.image:
                public_id = field_public_id(image.image)
                current.append((cloudinary_url(public_id), public_id))
        return {
            "title": obj.name,
            "slug": obj.slug,
            "projectType": obj.project_type,
            "description": {lang: (description.get(lang) or "").strip() for lang in LANGS},
            "details": {lang: (details.get(lang) or "").strip() for lang in LANGS},
            "stack": [logo for logo in logos if logo in STACK],
            **self._lighthouse(payload.get("lighthouseMobile"), "lhMobile"),
            **self._lighthouse(payload.get("lighthouseDesktop"), "lhDesktop"),
            "liveUrl": payload.get("liveUrl") or "",
            "ownProject": payload.get("ownProject") is True,
            "previewVideo": field_public_id(obj.preview_video),
            "status": "published" if active else "draft",
            "publishedAt": iso(obj.created_at) if active else None,
            "sortOrder": order if isinstance(order, int) else AUTO_ORDER_BASE - obj.id,
            "images": image_records(current, extra.get("images")),
        }

    def _lighthouse_payload(self, record, prefix, label):
        out = []
        for key, suffix in LIGHTHOUSE:
            value = number(record, f"{prefix}{suffix}", label=f"{label} {key}", integer=True, minimum=0, maximum=100)
            if value is None:
                raise RecordError(f"{label} {key}: kötelező mező")
            out.append({"label": key, "value": value})
        return out

    def apply(self, obj, record):
        name = text(record, "title", 200, required=True, label="Név")
        slug = text(record, "slug", 220) or slugify(name)[:210]
        unique(Project, "slug", slug, obj, "URL")
        stack = [logo for logo in string_list(record, "stack") if logo in STACK]
        if not stack:
            raise RecordError("Stack: válassz ki legalább 1 technológiát")
        live_url = text(record, "liveUrl", 500)
        if live_url and urlparse(live_url).scheme not in ("http", "https"):
            raise RecordError("Élő link: érvénytelen URL")
        order = sort_order(record, AUTO_ORDER_BASE)
        images = record_images(record)
        public_ids = [image_public_id(img) for img in images]
        video = text(record, "previewVideo", 255)
        if video.startswith("http"):
            video = extract_public_id(video) or video

        obj.name = name
        obj.slug = slug
        obj.project_type = text(record, "projectType", 100, required=True, label="Projekt típusa")
        obj.description = json.dumps(
            {
                "description": localized(record, "description"),
                "details": localized(record, "details"),
                "stack": [{"name": STACK[logo], "logo": logo} for logo in stack],
                "lighthouseMobile": self._lighthouse_payload(record, "lhMobile", "Lighthouse mobil"),
                "lighthouseDesktop": self._lighthouse_payload(record, "lhDesktop", "Lighthouse asztali"),
                "liveUrl": live_url,
                "isActive": is_published(record),
                "ownProject": record.get("ownProject") is True,
                "order": order if order < AUTO_ORDER_BASE // 2 else None,
            },
            ensure_ascii=False,
        )
        obj.preview_image = public_ids[0] if public_ids else None
        obj.preview_video = video or None
        obj.save()

        wanted = public_ids[1:]
        existing = [field_public_id(i.image) for i in obj.extra_images.all()]
        if existing != wanted:
            obj.extra_images.all().delete()
            ProjectImage.objects.bulk_create(
                [ProjectImage(project=obj, image=pid, order=i) for i, pid in enumerate(wanted)]
            )


# ─── blog (Article) ──────────────────────────────────────────────────────


class ArticleHandler(ContentHandler):
    model = Article
    prefix = "art-"

    def queryset(self):
        return Article.objects.order_by("-created_at")

    def to_record(self, obj, extra):
        current = []
        if obj.preview_image:
            public_id = field_public_id(obj.preview_image)
            current.append((cloudinary_url(public_id), public_id))
        return {
            "title": obj.title_hu,
            "titleI18n": {"en": obj.title_en, "de": obj.title_de},
            "excerpt": {lang: getattr(obj, f"description_{lang}") for lang in LANGS},
            "body": {lang: getattr(obj, f"body_{lang}") for lang in LANGS},
            "category": obj.category,
            "slug": obj.slug,
            "status": "published" if obj.is_published else "draft",
            "publishedAt": iso(obj.created_at),
            # Newest first, like the site.
            "sortOrder": -int(obj.created_at.timestamp()),
            "images": self._images(current, extra.get("images")),
        }

    @staticmethod
    def _images(current, saved):
        """The cover (the post's preview image, role "cover") first, then the
        images placed in the text (role "inline"). Only the cover has a
        database column; the others live in the CRM's saved list
        (CrmLink.extra) and on Cloudinary, linked from the body."""
        saved = [img for img in (saved or []) if isinstance(img, dict)] if isinstance(saved, list) else []
        cover = [{**img, "role": "cover"} for img in image_records(current, saved)]
        taken = {img.get("publicId") for img in cover if img.get("publicId")} | {img.get("url") for img in cover}
        # Older saves had no roles: their first image was the cover.
        has_roles = any(img.get("role") for img in saved)
        candidates = [img for img in saved if img.get("role") != "cover"] if has_roles else saved[1:]
        inline = [
            {**img, "role": "inline"}
            for img in candidates
            if img.get("url") and img.get("publicId") not in taken and img.get("url") not in taken
        ]
        return cover + inline

    def apply(self, obj, record):
        title = text(record, "title", 200, required=True, label="Cím")
        titles = localized(record, "titleI18n", ("en", "de"))
        bodies = localized(record, "body")
        for lang, name in (("en", "angol"), ("de", "német")):
            if bool(titles[lang]) != bool(bodies[lang]):
                raise RecordError(
                    f"Az {name} fordításhoz cím és szöveg is kell – töltsd ki mindkettőt, vagy hagyd üresen."
                )
            if len(titles[lang]) > 200:
                raise RecordError(f"Cím ({lang}): legfeljebb 200 karakter")
        slug = text(record, "slug", 220)
        if slug:
            unique(Article, "slug", slug, obj, "URL")
        images = record_images(record)
        excerpts = localized(record, "excerpt")

        obj.title_hu = title
        for lang in ("en", "de"):
            setattr(obj, f"title_{lang}", titles[lang])
        for lang in LANGS:
            setattr(obj, f"description_{lang}", excerpts[lang])
            setattr(obj, f"body_{lang}", bodies[lang])
        obj.slug = slug
        obj.category = choice(record, "category", Article.CATEGORY_CHOICES, Article.CATEGORY_PROFESSIONAL, "Kategória")
        obj.is_published = is_published(record)
        obj.created_at = parse_iso(record.get("publishedAt")) or obj.created_at or timezone.now()
        # Every image must be on Cloudinary (the body links to it). The cover is
        # the one marked "cover" (older CRM saves: the first image).
        for image in images:
            image_public_id(image)
        if any(image.get("role") for image in images):
            cover = next((image for image in images if image.get("role") == "cover"), None)
        else:
            cover = images[0] if images else None
        obj.preview_image = image_public_id(cover) if cover else None
        obj.save()


# ─── certificates ────────────────────────────────────────────────────────


def date_value(record, key, label, required=False):
    value = record.get(key)
    if not value:
        if required:
            raise RecordError(f"{label}: kötelező mező")
        return None
    parsed = parse_date(value) if isinstance(value, str) else None
    if parsed is None:
        raise RecordError(f"{label}: érvénytelen dátum")
    return parsed


class CertificateHandler(ContentHandler):
    model = Certificate
    prefix = "cert-"

    def to_record(self, obj, extra):
        return {
            "title": obj.title,
            "issuer": obj.issuer,
            "category": obj.category,
            "kind": obj.kind,
            "issuedOn": obj.issued_on.isoformat() if obj.issued_on else None,
            "expiresOn": obj.expires_on.isoformat() if obj.expires_on else None,
            "hours": float(obj.hours) if obj.hours is not None else None,
            "credentialUrl": obj.credential_url,
            "credentialId": obj.credential_id,
            "skills": obj.skills_list,
            "slug": "",
            "status": "published" if obj.is_active else "draft",
            "publishedAt": None,
            "sortOrder": obj.order,
            "images": image_records(
                [(obj.badge_image_url, None)] if obj.badge_image_url else [], extra.get("images")
            ),
        }

    def apply(self, obj, record):
        skills = ", ".join(string_list(record, "skills"))
        if len(skills) > 255:
            raise RecordError("Képességek: legfeljebb 255 karakter")
        credential_url = text(record, "credentialUrl", 500)
        if credential_url and urlparse(credential_url).scheme not in ("http", "https"):
            raise RecordError("Ellenőrző link: érvénytelen URL")
        images = record_images(record)
        obj.title = text(record, "title", 200, required=True, label="Megnevezés")
        obj.issuer = text(record, "issuer", 200, required=True, label="Kiállító")
        obj.category = choice(record, "category", Certificate.Category.choices, label="Kategória")
        obj.kind = choice(record, "kind", Certificate.Kind.choices, Certificate.Kind.EXAM, "Típus")
        obj.issued_on = date_value(record, "issuedOn", "Kiállítás dátuma", required=True)
        obj.expires_on = date_value(record, "expiresOn", "Lejárat")
        obj.hours = decimal(record, "hours", "Óraszám", max_digits=5, places=1)
        obj.credential_url = credential_url
        obj.credential_id = text(record, "credentialId", 120)
        obj.skills = skills
        obj.badge_image_url = image_url(images[0]) if images else ""
        obj.order = max(0, sort_order(record, 0))
        obj.is_active = is_published(record)
        obj.save()


# ─── reviews ─────────────────────────────────────────────────────────────


class ReviewHandler(MappedHandler):
    model = Review
    prefix = "rev-"
    # Un-approving a review hides it on the site, but the model's signal
    # only rebuilds on approval.
    needs_deploy = True

    def queryset(self):
        return Review.objects.order_by("-created_at")

    def to_record(self, obj, extra):
        return {
            "title": obj.name,
            "email": obj.email or "",
            "rating": obj.rating,
            "comment": obj.comment or "",
            "slug": "",
            "images": [],
            "status": "published" if obj.is_approved else "draft",
            "publishedAt": iso(obj.created_at) if obj.is_approved else None,
            "sortOrder": -int(obj.created_at.timestamp()),
        }

    def apply(self, obj, record):
        email = text(record, "email", 254)
        if email and "@" not in email:
            raise RecordError("E-mail: érvénytelen cím")
        rating = number(record, "rating", label="Értékelés", integer=True, minimum=0, maximum=5)
        if rating is None:
            raise RecordError("Értékelés: kötelező mező")
        obj.name = text(record, "title", 100, required=True, label="Név")
        obj.email = email or None
        obj.rating = rating
        obj.comment = text(record, "comment") or None
        obj.is_approved = is_published(record)
        obj.save()


# ─── news (News + NewsParagraph) ─────────────────────────────────────────


class NewsHandler(MappedHandler):
    model = News
    prefix = "news-"
    # News has no published flag; the CRM status is kept with the link.
    extra_keys = MappedHandler.extra_keys + ("status",)

    def queryset(self):
        return News.objects.prefetch_related("paragraphs").order_by("-created_at")

    def to_record(self, obj, extra):
        status = extra.get("status") if extra.get("status") in ("draft", "published") else "published"
        return {
            "title": obj.title,
            "body": "\n\n".join(p.text for p in obj.paragraphs.all()),
            "slug": "",
            "images": [],
            "status": status,
            "publishedAt": iso(obj.created_at) if status == "published" else None,
            "sortOrder": -int(obj.created_at.timestamp()),
        }

    def apply(self, obj, record):
        obj.title = text(record, "title", 255, required=True, label="Cím")
        obj.save()
        body = (record.get("body") or "") if isinstance(record.get("body"), str) else ""
        paragraphs = [p.strip() for p in body.replace("\r\n", "\n").split("\n\n") if p.strip()]
        if [p.text for p in obj.paragraphs.all()] != paragraphs:
            obj.paragraphs.all().delete()
            NewsParagraph.objects.bulk_create(
                [NewsParagraph(news=obj, text=p, order=i) for i, p in enumerate(paragraphs)]
            )


# ─── site checks (read-only) ─────────────────────────────────────────────


class SiteCheckHandler(MappedHandler):
    """The free website checks visitors ran (sitecheck.SiteCheck): which sites
    they looked at is a lead signal. Read-only: the CRM lists them and can turn
    one into a company + deal; deleting removes the row."""

    model = SiteCheck
    prefix = "chk-"
    # Only the recent ones: the table grows with every check.
    LIMIT = 300

    def queryset(self):
        return SiteCheck.objects.order_by("-created_at")[: self.LIMIT]

    def to_record(self, obj, extra):
        host = (urlparse(obj.url).hostname or obj.url).removeprefix("www.")
        return {
            "url": obj.url,
            "host": host,
            "strategy": obj.strategy,
            "language": obj.site_language,
            "scores": {
                "performance": obj.performance,
                "accessibility": obj.accessibility,
                "bestPractices": obj.best_practices,
                "seo": obj.seo,
            },
            "checkedAt": iso(obj.created_at),
        }

    def apply(self, obj, record):
        raise RecordError("A weboldal-ellenőrzések nem szerkeszthetők.")


# ─── orders from merengo.eu ──────────────────────────────────────────────


class MerengoOrderHandler(MappedHandler):
    """The orders sent in at merengo.eu (merengo.Order). Only the status can be
    changed here: the rest is what the customer wrote. Deleting one also deletes
    files at Cloudinary and writes to the customer: see merengo.offers.DeleteView."""

    model = Order
    prefix = "mo-"
    extra_keys = ()

    def queryset(self):
        return Order.objects.exclude(status=Order.Status.DRAFT).select_related("gift").prefetch_related("files")

    @staticmethod
    def handed_over(obj):
        """Whether the customer has got the letter with the gift."""
        return hasattr(obj, "gift") and obj.gift.sent_at is not None

    def deals(self):
        if not hasattr(self, "_deals"):
            links = CrmLink.objects.filter(collection="merengo-orders")
            self._deals = dict(links.values_list("object_id", "record_id"))
        return self._deals

    def to_record(self, obj, extra):
        return {
            "name": obj.name,
            "email": obj.email,
            "phone": obj.phone,
            "language": obj.language,
            "status": obj.status,
            "occasion": obj.get_occasion_display(),
            "neededBy": obj.needed_by.isoformat() if obj.needed_by else None,
            "recipient": obj.recipient,
            "scene": obj.get_scene_display(),
            "sceneIdea": obj.scene_idea,
            "sceneTitle": obj.scene_title,
            "sceneMusic": obj.get_scene_music_display(),
            "places": [
                {**place, "music": Order.Music(place["music"]).label if place.get("music") else ""}
                for place in obj.places
            ],
            "figures": obj.figures,
            "extras": obj.extras(),
            "number": obj.number,
            "price": obj.price or None,
            "billing": obj.billing or None,
            "payment": obj.get_payment_display(),
            "earlyStart": obj.early_start,
            "finalPrice": obj.final_price,
            "workDays": obj.work_days,
            "offeredAt": iso(obj.offered_at),
            "paidAt": iso(obj.paid_at),
            "invoicedAt": iso(obj.invoiced_at),
            "letter": obj.letter,
            "card": obj.get_card_display(),
            "reference": obj.reference,
            "submittedAt": iso(obj.submitted_at),
            "finishedAt": iso(obj.finished_at),
            "handedOver": self.handed_over(obj),
            "filesDeletedAt": iso(obj.files_deleted_at),
            "onlineUntil": iso(obj.online_until()),
            "expiryWarnedAt": iso(obj.expiry_warned_at),
            "keepDays": settings.MERENGO_KEEP_DAYS,
            "dealId": self.deals().get(obj.pk),
            "files": [
                {
                    "id": file.pk,
                    "kind": file.kind,
                    "name": file.name,
                    "note": file.note,
                    "place": file.place,
                    "figure": file.figure,
                    "size": file.size,
                }
                for file in obj.files.all()
            ],
        }

    def apply(self, obj, record):
        if obj.pk is None:
            raise RecordError("Rendelés csak a merengo.eu oldalon adható le.")
        status = choice(
            record, "status", [c for c in Order.Status.choices if c[0] != Order.Status.DRAFT], label="Állapot"
        )
        # These come with a letter to the customer (merengo/offers.py, merengo/gifts.py).
        if status != obj.status and (
            (status == Order.Status.AWAITING and not obj.offered_at)
            or (status in (Order.Status.PAID, Order.Status.IN_PROGRESS) and not obj.paid_at)
            or (status == Order.Status.DELIVERED and not self.handed_over(obj))
        ):
            raise RecordError("Ezt az állapotot a rendelés oldalán lévő gomb állítja be, levéllel együtt.")
        obj.status = status
        obj.save(update_fields=["status", "finished_at", "expiry_warned_at"])

    def delete(self, record_id):
        raise RecordError("Rendelést csak az adminban lehet törölni, a fájljaival együtt.")


MAPPED = {
    "addon:packages:items": PackageHandler,
    "addon:portfolio:items": ProjectHandler,
    "addon:articles:items": ArticleHandler,
    "addon:certificates:items": CertificateHandler,
    "addon:reviews:items": ReviewHandler,
    "addon:news:items": NewsHandler,
    "addon:sitechecks:items": SiteCheckHandler,
    "addon:merengo:orders": MerengoOrderHandler,
}
