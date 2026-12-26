"""The e-mails that customers of merengo.eu get, from its own mailbox.

Each is a pair of templates in templates/merengo/mail/: HTML and plain text.
"""

from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone

from .models import Order
from .prices import forints, price_text

BUDAPEST = ZoneInfo("Europe/Budapest")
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
    ("Megírjuk az árat és a határidőt.", "E-mailben küldjük el, és te döntöd el, elfogadod-e."),
    ("Megépítjük az emléket.", "Csak azután kezdünk neki, hogy elfogadtad."),
    ("Megkapod a QR-kártyát.", "Elküldheted, vagy kinyomtatva át is adhatod."),
]


def day(date):
    return f"{date.year}. {MONTHS[date.month - 1]} {date.day}."


def moment(at):
    local = at.astimezone(BUDAPEST)
    return f"{day(local)} {local:%H:%M:%S}"


def is_configured():
    return bool(settings.EMAIL_HOST and settings.MERENGO_EMAIL_USER and settings.MERENGO_EMAIL_PASSWORD)


def _send(template, subject, to, context):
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


def send_receipt(withdrawal):
    context = {"withdrawal": withdrawal, "at": moment(withdrawal.created_at)}
    sent = _send("withdrawal", "Megkaptuk az elállásodat", withdrawal.email, context)
    if sent:
        withdrawal.receipt_sent_at = timezone.now()
        withdrawal.save(update_fields=["receipt_sent_at"])
    return sent
