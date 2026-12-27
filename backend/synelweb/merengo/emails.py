"""The e-mails that customers of merengo.eu get, from its own mailbox.

Each is a pair of templates in templates/merengo/mail/: HTML and plain text.
"""

from datetime import timedelta
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone

from . import cards
from .models import Order
from .prices import EXTENSION_PER_YEAR, forints, price_text

BUDAPEST = ZoneInfo("Europe/Budapest")
# How long an offer stands; the terms on merengo.eu say the same.
PAY_DAYS = 8
MONTHS = "január február március április május június július augusztus szeptember október november december".split()

# Pictures on merengo.eu; a scene of their own has none yet.
SCENE_IMAGES = {
    Order.Scene.ROSE_GARDEN: "/minta/rozsakert.jpg",
    Order.Scene.CHERRY_TREE: "/minta/cseresznyefa.jpg",
    Order.Scene.PAVILION: "/minta/evfordulo.jpg",
    Order.Scene.CAKE: "/minta/szuletesnap.jpg",
    Order.Scene.BUBBLE_MEADOW: "/minta/anyaknapja.jpg",
    Order.Scene.FLOWER_WAGON: "/minta/nevnap.jpg",
    Order.Scene.FIRESIDE: "/minta/kandallo.jpg",
    Order.Scene.CHRISTMAS_TREE: "/minta/fa.jpg",
}

STEPS = [
    ("Átnézzük.", "Megnézzük a képeidet és a történeteidet. Ha valami hiányzik, írunk."),
    ("Megírjuk az árat és a határidőt.", "E-mailben küldjük el, a fizetéshez szükséges adatokkal együtt."),
    ("Megépítjük az emléket.", "Csak azután kezdünk neki, hogy kifizetted. A fizetéssel fogadod el az ajánlatot."),
    ("Megkapod a QR-kártyát.", "Elküldheted, vagy kinyomtatva át is adhatod."),
]


def day(date):
    return f"{date.year}. {MONTHS[date.month - 1]} {date.day}."


def moment(at):
    local = at.astimezone(BUDAPEST)
    return f"{day(local)} {local:%H:%M:%S}"


def is_configured():
    return bool(settings.EMAIL_HOST and settings.MERENGO_EMAIL_USER and settings.MERENGO_EMAIL_PASSWORD)


def _send(template, subject, to, context, attachments=()):
    if not is_configured():
        return False
    context = {
        "subject": subject,
        "site": settings.MERENGO_SITE_URL,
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


def _details(order):
    """What they ordered, in short; their stories and the letter stay out of the mail."""
    names = [figure["name"] for figure in order.figures]
    own = order.files.filter(kind="audio").count()
    free = bool(order.scene_music) + sum(bool(place.get("music")) for place in order.places)
    music = [f"{own} saját"] * bool(own) + [f"{free} jogdíjmentes"] * bool(free)
    rows = [
        ("Alkalom", order.get_occasion_display()),
        ("Kinek szól", order.recipient),
        ("Fő helyszín", "Egyedi helyszín" if order.scene == Order.Scene.CUSTOM else order.get_scene_display()),
        ("Felirat fölötte", order.scene_title),
        ("További helyszínek", ", ".join(place["title"] for place in order.places)),
        ("3D modellek", ", ".join(names)),
        ("Zene", ", ".join(music)),
        ("QR-kártya", order.get_card_display()),
        ("Mikorra kell", day(order.needed_by) if order.needed_by else ""),
    ]
    return [row for row in rows if row[1]]


def confirmation(order):
    """The subject and the context of the e-mail about an order that has arrived."""
    image = SCENE_IMAGES.get(order.scene)
    return f"Megkaptuk a rendelésed ({order.number})", {
        "order": order,
        "steps": STEPS,
        "scene_image": settings.MERENGO_SITE_URL + image if image else "",
        "details": _details(order),
        "lines": [(line["name"], forints(line["amount"])) for line in order.price.get("lines", [])],
        "total": price_text(order.price),
    }


def send_confirmation(order):
    subject, context = confirmation(order)
    return _send("order", subject, order.email, context)


def _terms():
    """The general terms as a file: the contract has to be confirmed together with them."""
    response = requests.get(f"{settings.MERENGO_SITE_URL}/aszf.pdf", timeout=10)
    response.raise_for_status()
    return "merengo-aszf.pdf", response.content, "application/pdf"


def billing_lines(order):
    billing = order.billing
    if not billing:
        return []
    lines = [billing["name"], f"{billing['zip']} {billing['city']}, {billing['address']}"]
    if billing["country"] != "Magyarország":
        lines.append(billing["country"])
    if billing["taxNumber"]:
        lines.append(f"Adószám: {billing['taxNumber']}")
    return lines


def ready(order):
    start = "a fizetés beérkezése után" if order.early_start else "a fizetéstől számított 14 nap letelte után"
    return f"{start} {order.work_days} munkanapon belül"


def offer(order, note="", card=""):
    """The subject and the context of the e-mail that accepts an order and asks for its price.

    `card`: the link to pay it by card, if they can."""
    price = order.price
    shown = [(line["name"], forints(line["amount"])) for line in price.get("lines", [])]
    account = settings.MERENGO_BANK_ACCOUNT
    transfer = [
        ("Kedvezményezett", settings.MERENGO_BANK_HOLDER),
        ("Számlaszám", account),
        ("Bank", settings.MERENGO_BANK_NAME),
        ("Összeg", forints(order.final_price)),
        ("Közlemény", order.number),
    ]
    return f"Elfogadtuk a rendelésed, így fizethetsz ({order.number})", {
        "order": order,
        "note": note,
        "card": card,
        # Only while they still add up to the price
        "lines": shown if price.get("total") == order.final_price else [],
        "total": forints(order.final_price),
        "ready": ready(order),
        "transfer": [row for row in transfer if row[1]],
        "pay_by": day((timezone.now() + timedelta(days=PAY_DAYS)).astimezone(BUDAPEST)),
        "billing": billing_lines(order),
    }


def send_offer(order, note="", card=""):
    subject, context = offer(order, note, card)
    return _send("offer", subject, order.email, context)


def send_paid(order):
    """The confirmation of the contract, with the terms and their request to start early."""
    context = {
        "order": order,
        "total": forints(order.final_price),
        "paid_on": day(order.paid_at.astimezone(BUDAPEST)),
        "ready": ready(order),
        "details": _details(order),
    }
    subject = f"Megérkezett a fizetésed ({order.number})"
    return _send("paid", subject, order.email, context, [_terms()])


def send_gift(order, note=""):
    """The finished gift: its address, its password, and the card with the code of the address."""
    gift = order.gift
    context = {
        "order": order,
        "gift": gift,
        "note": note,
        "until": day(order.online_until().astimezone(BUDAPEST)),
        "fee": forints(EXTENSION_PER_YEAR),
    }
    card = cards.draw(order.card, gift.url)
    attachments = [
        ("merengo-qr-kartya.png", cards.png(card), "image/png"),
        ("merengo-qr-kartya-nyomtatashoz.pdf", cards.pdf(card), "application/pdf"),
    ]
    return _send("gift", f"Elkészült az emléked ({order.number})", order.email, context, attachments)


def send_expiry(order):
    """The two years are nearly over; `online_until` is worked out as if it had been sent now."""
    context = {
        "order": order,
        "until": day(order.online_until().astimezone(BUDAPEST)),
        "fee": forints(EXTENSION_PER_YEAR),
    }
    return _send("expiry", f"Hamarosan lejár az emléked ({order.number})", order.email, context)


def send_extension(order, note=""):
    context = {"order": order, "note": note, "until": day(order.online_until().astimezone(BUDAPEST))}
    return _send("extension", f"Meghosszabbítottuk az emléked ({order.number})", order.email, context)


def send_receipt(withdrawal):
    context = {"withdrawal": withdrawal, "at": moment(withdrawal.created_at)}
    sent = _send("withdrawal", "Megkaptuk az elállásodat", withdrawal.email, context)
    if sent:
        withdrawal.receipt_sent_at = timezone.now()
        withdrawal.save(update_fields=["receipt_sent_at"])
    return sent
