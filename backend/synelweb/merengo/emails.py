"""The e-mails that customers of merengo.eu get, from its own mailbox.

Each is a pair of templates in templates/merengo/mail/: HTML and plain text, in the
language they ordered in (see translations.py).
"""

import math
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone

from packages.models import ExchangeRate

from . import cards
from .models import Order
from .prices import EXTENSION_PER_YEAR, forints
from .translations import translate

BUDAPEST = ZoneInfo("Europe/Budapest")
# How long an offer stands; the terms on merengo.eu say the same.
PAY_DAYS = 8
MONTHS = {
    "hu": "január február március április május június július augusztus szeptember október november december".split(),
    "en": "January February March April May June July August September October November December".split(),
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split(),
}
PAGES = {
    "home": {"hu": "", "en": "/en", "de": "/de"},
    "terms": {"hu": "/aszf", "en": "/en/terms", "de": "/de/agb"},
    "payment": {"hu": "/fizetes", "en": "/en/payment", "de": "/de/bezahlen"},
}

# Pictures on merengo.eu; a scene of their own has none yet.
SCENE_IMAGES = {
    Order.Scene.ROSE_GARDEN: "/minta/rozsakert.jpg",
    Order.Scene.CHERRY_TREE: "/minta/cseresznyefa.jpg",
    Order.Scene.PAVILION: "/minta/evfordulo.jpg",
    Order.Scene.CAKE: "/minta/szuletesnap.jpg",
    Order.Scene.BUBBLE_MEADOW: "/minta/anyaknapja.jpg",
    Order.Scene.KITCHEN: "/minta/konyha.jpg",
    Order.Scene.FLOWER_WAGON: "/minta/nevnap.jpg",
    Order.Scene.ARBOUR: "/minta/lugas.jpg",
    Order.Scene.GARDEN_PARTY: "/minta/kertibuli.jpg",
    Order.Scene.FLOWER_SHOP: "/minta/viragbolt.jpg",
    Order.Scene.HEROINE: "/minta/hosno.jpg",
    Order.Scene.TULIP_FIELD: "/minta/tulipan.jpg",
    Order.Scene.FIRESIDE: "/minta/kandallo.jpg",
    Order.Scene.CHRISTMAS_TREE: "/minta/fa.jpg",
}

STEPS = [
    ("Átnézzük.", "Megnézzük a képeidet és a történeteidet. Ha valami hiányzik, írunk."),
    ("Megírjuk az árat és a határidőt.", "E-mailben küldjük el, a fizetéshez szükséges adatokkal együtt."),
    ("Megépítjük az emléket.", "Csak azután kezdünk neki, hogy kifizetted. A fizetéssel fogadod el az ajánlatot."),
    ("Megkapod a QR-kártyát.", "Elküldheted, vagy kinyomtatva át is adhatod."),
]


def day(date, language="hu"):
    month = MONTHS[language][date.month - 1]
    if language == "hu":
        return f"{date.year}. {month} {date.day}."
    return f"{date.day}{'.' if language == 'de' else ''} {month} {date.year}"


def moment(at, language="hu"):
    local = at.astimezone(BUDAPEST)
    return f"{day(local, language)} {local:%H:%M:%S}" + ("" if language == "hu" else f" ({local:%Z})")


def counted(language, number, text):
    """`text` with {n}; translated on its own for one."""
    return translate(language, text.replace("{n}", "1") if number == 1 else text).format(n=number)


def _line(language, name):
    """A line of the price, which is saved in Hungarian (see prices.py): "2 kisállat"."""
    number, rest = re.fullmatch(r"(?:(\d+) )?(.+)", name).groups()
    return counted(language, int(number), "{n} " + rest) if number else translate(language, rest)


def _lines(order):
    return [(_line(order.language, line["name"]), forints(line["amount"])) for line in order.price.get("lines", [])]


def total(language, amount):
    """In forints; abroad also what that is about, as the site shows it (src/currency.ts there)."""
    code, sign = {"en": ("USD", "${}"), "de": ("EUR", "{} €")}.get(language, ("", ""))
    rate = code and ExchangeRate.objects.filter(target_currency=code).first()
    if not rate:
        return forints(amount)
    return f"{forints(amount)} (≈ {sign.format(math.ceil(amount * rate.rate))})"


def iban(account):
    """The international form of a Hungarian account number."""
    digits = re.sub(r"\D", "", account)
    if account[:2].isalpha() or len(digits) not in (16, 24):
        return account
    digits = digits.ljust(24, "0")
    # HU00 moved to the end, with the letters as numbers
    check = 98 - int(digits + "173000") % 97
    whole = f"HU{check:02}{digits}"
    return " ".join(whole[i : i + 4] for i in range(0, len(whole), 4))


def is_configured():
    return bool(settings.EMAIL_HOST and settings.MERENGO_EMAIL_USER and settings.MERENGO_EMAIL_PASSWORD)


def _send(template, subject, to, context, attachments=(), language="hu"):
    if not is_configured():
        return False
    context = {
        "subject": subject,
        "language": language,
        "site": settings.MERENGO_SITE_URL,
        "home": settings.MERENGO_SITE_URL + PAGES["home"][language],
        "terms": settings.MERENGO_SITE_URL + PAGES["terms"][language],
        "reply_to": settings.MERENGO_REPLY_TO,
        **context,
    }
    message = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string(f"merengo/mail/{template}.txt", context).strip() + "\n",
        from_email=f"Merengő <{settings.MERENGO_EMAIL_USER}>",
        to=[to],
        reply_to=[settings.MERENGO_REPLY_TO],
        headers={"Auto-Submitted": "auto-generated"},
        connection=get_connection(
            username=settings.MERENGO_EMAIL_USER, password=settings.MERENGO_EMAIL_PASSWORD
        ),
    )
    for attachment in attachments:
        message.attach(*attachment)
    message.attach_alternative(render_to_string(f"merengo/mail/{template}.html", context), "text/html")
    return message.send(fail_silently=False) == 1


def _write(order, template, subject, context, attachments=()):
    subject = translate(order.language, subject).format(number=order.number)
    return _send(template, subject, order.email, {"order": order, **context}, attachments, order.language)


def _details(order):
    """What they ordered, in short; their stories and the letter stay out of the mail."""
    language = order.language
    names = [figure["name"] for figure in order.figures]
    own = order.files.filter(kind="audio").count()
    free = bool(order.scene_music) + sum(bool(place.get("music")) for place in order.places)
    music = [counted(language, own, "{n} saját")] * bool(own) + [counted(language, free, "{n} jogdíjmentes")] * bool(free)
    rows = [
        ("Alkalom", order.occasion and translate(language, order.get_occasion_display())),
        ("Kinek szól", order.recipient),
        ("Fő helyszín", _scene(order)),
        ("Felirat fölötte", order.scene_title),
        ("További helyszínek", ", ".join(place["title"] for place in order.places)),
        ("3D modellek", ", ".join(names)),
        ("Zene", ", ".join(music)),
        ("QR-kártya", order.card and translate(language, order.get_card_display())),
        ("Mikorra kell", day(order.needed_by, language) if order.needed_by else ""),
    ]
    return [(translate(language, label), value) for label, value in rows if value]


def _scene(order):
    if not order.scene:
        return ""
    name = "Egyedi helyszín" if order.scene == Order.Scene.CUSTOM else order.get_scene_display()
    return translate(order.language, name)


def scene_image(order):
    image = SCENE_IMAGES.get(order.scene)
    if not image:
        return ""
    if order.language != "hu":
        image = image.replace("/minta/", f"/minta/{order.language}/")
    return settings.MERENGO_SITE_URL + image


def send_confirmation(order):
    price = order.price
    whole = price and total(order.language, price["total"])
    if whole and price["atLeast"]:
        whole = translate(order.language, "{price}-tól").format(price=whole)
    context = {
        "steps": [[translate(order.language, text) for text in step] for step in STEPS],
        "scene_image": scene_image(order),
        "scene_name": _scene(order),
        "details": _details(order),
        "lines": _lines(order),
        "total": whole,
    }
    return _write(order, "order", "Megkaptuk a rendelésed ({number})", context)


def _terms(language):
    """The general terms as files: the contract has to be confirmed together with them.

    Translated too, but it is the Hungarian version that counts."""
    files = [("aszf.pdf", "merengo-aszf.pdf")]
    if language != "hu":
        files.insert(0, (f"aszf-{language}.pdf", {"en": "merengo-terms.pdf", "de": "merengo-agb.pdf"}[language]))
    attachments = []
    for file, name in files:
        response = requests.get(f"{settings.MERENGO_SITE_URL}/{file}", timeout=10)
        response.raise_for_status()
        attachments.append((name, response.content, "application/pdf"))
    return attachments


def billing_lines(order):
    billing = order.billing
    if not billing:
        return []
    lines = [billing["name"], f"{billing['zip']} {billing['city']}, {billing['address']}"]
    if billing["country"] != "Magyarország":
        lines.append(billing["country"])
    if billing["taxNumber"]:
        lines.append(f"{translate(order.language, 'Adószám')}: {billing['taxNumber']}")
    return lines


def ready(order, language=None):
    return counted(language or order.language, order.work_days, "a fizetés beérkezése után {n} munkanapon belül")


def send_offer(order, note="", card=""):
    """Accepts an order and asks for its price.

    `card`: the link to pay it by card, if they can."""
    language = order.language
    abroad = language != "hu"
    account = settings.MERENGO_BANK_ACCOUNT
    transfer = [
        ("Kedvezményezett", settings.MERENGO_BANK_HOLDER),
        ("Számlaszám", iban(account) if abroad else account),
        ("BIC", settings.MERENGO_BANK_BIC if abroad else ""),
        ("Bank", settings.MERENGO_BANK_NAME),
        ("Összeg", forints(order.final_price)),
        ("Közlemény", order.number),
    ]
    context = {
        "note": note,
        "card": card,
        # Only while they still add up to the price
        "lines": _lines(order) if order.price.get("total") == order.final_price else [],
        "total": total(language, order.final_price),
        "ready": ready(order),
        "transfer": [(label if label == "BIC" else translate(language, label), value) for label, value in transfer if value],
        "pay_by": day((timezone.now() + timedelta(days=PAY_DAYS)).astimezone(BUDAPEST), language),
        "billing": billing_lines(order),
    }
    return _write(order, "offer", "Elfogadtuk a rendelésed, így fizethetsz ({number})", context)


def send_paid(order):
    """The confirmation of the contract, with the terms and their request to start early."""
    context = {
        "total": forints(order.final_price),
        "paid_on": day(order.paid_at.astimezone(BUDAPEST), order.language),
        "ready": ready(order),
        "details": _details(order),
    }
    return _write(order, "paid", "Megérkezett a fizetésed ({number})", context, _terms(order.language))


def send_invoice(order, pdf):
    name = {"hu": "merengo-szamla", "en": "merengo-invoice", "de": "merengo-rechnung"}[order.language]
    attachments = [(f"{name}-{order.number}.pdf", pdf, "application/pdf")]
    return _write(order, "invoice", "A számlád ({number})", {}, attachments)


def _until(order):
    return day(order.online_until().astimezone(BUDAPEST), order.language)


def send_gift(order, note=""):
    """The finished gift: its address, its password, and the card with the code of the address."""
    gift = order.gift
    context = {
        "gift": gift,
        "note": note,
        "until": _until(order),
        "fee": forints(EXTENSION_PER_YEAR),
    }
    card = cards.draw(order.card, gift.url, order.language)
    name = {"hu": "merengo-qr-kartya", "en": "merengo-qr-card", "de": "merengo-qr-karte"}[order.language]
    attachments = [
        (f"{name}.png", cards.png(card), "image/png"),
        (f"{name}-a4.pdf", cards.pdf(card), "application/pdf"),
    ]
    return _write(order, "gift", "Elkészült az emléked ({number})", context, attachments)


def send_expiry(order):
    """The two years are nearly over; `online_until` is worked out as if it had been sent now."""
    context = {"until": _until(order), "fee": forints(EXTENSION_PER_YEAR)}
    return _write(order, "expiry", "Hamarosan lejár az emléked ({number})", context)


def send_extension(order, note=""):
    return _write(order, "extension", "Meghosszabbítottuk az emléked ({number})", {"note": note, "until": _until(order)})


def send_deleted(order, note=""):
    context = {"note": note, "paid": forints(order.final_price) if order.paid_at else ""}
    return _write(order, "deleted", "Töröltük a rendelésed ({number})", context)


def send_receipt(withdrawal):
    language = withdrawal.language
    context = {"withdrawal": withdrawal, "at": moment(withdrawal.created_at, language)}
    subject = translate(language, "Megkaptuk az elállásodat")
    sent = _send("withdrawal", subject, withdrawal.email, context, language=language)
    if sent:
        withdrawal.receipt_sent_at = timezone.now()
        withdrawal.save(update_fields=["receipt_sent_at"])
    return sent
