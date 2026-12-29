"""Everything we need to build an order, for the CRM to download.

GET /crm-api/merengo/orders/<id>/package/   a ZIP: the description, and the original files in
                                            a folder for each scene, place and figure
GET /crm-api/merengo/orders/<id>/brief/     {text}: the same description, to be copied

The customer's e-mail address, phone number and billing details are left out: they are not
needed for the work.
"""

import logging
import os
import re
import zipfile

import requests
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response

from . import storage
from .crm import FileView
from .models import Order, OrderFile

logger = logging.getLogger(__name__)

NOT_IN_NAMES = re.compile(r'[<>:"/\\|?*\x00-\x1f\s]+')


def safe(name, length=60):
    """`name` as a file name that every system accepts."""
    return NOT_IN_NAMES.sub(" ", name)[:length].strip(" .") or "nevtelen"


def sections(order):
    """[(title, [lines], [(name in the ZIP, file)])], in the order of the memory itself."""
    files = list(order.files.all())
    kinds = OrderFile.Kind

    def of(*wanted, **where):
        return [f for f in files if f.kind in wanted and all(getattr(f, k) == v for k, v in where.items())]

    def music(label, own):
        return [f"Jogdíjmentes zene: {label}"] * bool(label) + ["Saját zene: a mappában"] * bool(own)

    songs = of(kinds.AUDIO, place=None)
    found = [
        (
            f"Fő helyszín - {order.get_scene_display()}",
            [f"Felirat fölötte: {order.scene_title}"]
            + [f"Az elképzelése: {order.scene_idea}"] * bool(order.scene_idea)
            + music(order.get_scene_music_display(), songs),
            of(kinds.MEMORY) + songs,
        )
    ]
    for number, place in enumerate(order.places, 1):
        songs = of(kinds.AUDIO, place=number)
        label = Order.Music(place["music"]).label if place.get("music") else ""
        found.append(
            (f"{number}. helyszín - {place['title']}", [place["story"], *music(label, songs)],
             of(kinds.PLACE, place=number) + songs)
        )  # fmt: skip
    for number, figure in enumerate(order.figures, 1):
        kind = "Kisállat" if figure["kind"] == "pet" else "Személy"
        found.append((f"{kind} {number} - {figure['name']}", [figure["about"]], of(kinds.MODEL, figure=number)))
    listed = {file.pk for _, _, some in found for file in some}
    rest = [file for file in files if file.pk not in listed]
    if rest:
        found.append(("Egyéb", [], rest))
    return [
        (title, lines, [(_name(folder, number, title, file), file) for number, file in enumerate(some, 1)])
        for folder, (title, lines, some) in enumerate(found, 1)
    ]


def _name(folder, number, title, file):
    """What the customer wrote about a picture is the best name for it."""
    stem, ending = os.path.splitext(file.name)
    ending = f".{file.format}" if file.format else ending
    about = file.note if file.kind != OrderFile.Kind.AUDIO else f"zene - {stem}"
    return f"{folder:02} {safe(title)}/{number:02} {safe(about or stem)}{ending}"


def brief(order):
    text = [f"MERENGŐ {order.number}", ""]
    rows = [
        ("Alkalom", order.get_occasion_display()),
        ("Kinek szól", order.recipient),
        ("Megrendelő", order.name),
        ("Mikorra kell", order.needed_by and order.needed_by.isoformat()),
        ("Nyelv", order.get_language_display()),
        ("QR-kártya", order.get_card_display()),
        ("Megmutatható referenciaként", "igen" if order.reference else "nem"),
    ]
    text += [f"{label}: {value}" for label, value in rows if value]
    for title, lines, files in sections(order):
        text += ["", title.upper(), *lines]
        for name, file in files:
            note = f" ({file.note})" if file.note else ""
            text.append(f"- {name.split('/', 1)[1]}{note}")
    if order.letter:
        text += ["", "A LEVÉL", order.letter]
    return "\n".join(text) + "\n"


def fetch(file):
    """The original; tried twice. None if it cannot be had."""
    for _ in range(2):
        try:
            answer = requests.get(storage.private_link(file), timeout=(5, 60))
            answer.raise_for_status()
            return answer.content
        except requests.RequestException as error:
            # Not the exception itself: it has the signed address in it.
            logger.warning("Could not fetch the Merengő file %s: %s", file.pk, type(error).__name__)
    return None


class Pipe:
    """What zipfile writes, handed on piece by piece: the whole never has to fit in memory."""

    def __init__(self):
        self.pieces = []

    def write(self, data):
        self.pieces.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self):
        pieces, self.pieces = self.pieces, []
        return b"".join(pieces)


def pack(order):
    pipe = Pipe()
    missing = []
    root = f"{order.number} {safe(order.name)}"
    when = timezone.localtime().timetuple()[:6]

    def entry(name):
        info = zipfile.ZipInfo(f"{root}/{name}", when)
        info.external_attr = 0o644 << 16
        return info

    # Pictures and songs are compressed already.
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED) as package:
        # With a BOM, so that Notepad shows the accents.
        package.writestr(entry("leiras.txt"), brief(order).encode("utf-8-sig"))
        yield pipe.take()
        for _, _, files in sections(order):
            for name, file in files:
                content = fetch(file)
                if content is None:
                    missing.append(name)
                    continue
                package.writestr(entry(name), content)
                yield pipe.take()
        if missing:
            text = "Ezeket most nem sikerült letölteni, próbáld újra:\n\n" + "\n".join(missing) + "\n"
            package.writestr(entry("HIANYZO FAJLOK.txt"), text.encode("utf-8-sig"))
    yield pipe.take()


class OrderFilesView(FileView):
    def order(self, pk):
        return get_object_or_404(Order.objects.exclude(status=Order.Status.DRAFT).prefetch_related("files"), pk=pk)


class PackageView(OrderFilesView):
    def perform_content_negotiation(self, request, force=False):
        # Opened by the browser, which does not ask for JSON.
        return super().perform_content_negotiation(request, force=True)

    def get(self, request, pk):
        order = self.order(pk)
        response = StreamingHttpResponse(pack(order), content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="merengo-{order.number}.zip"'
        response["Cache-Control"] = "private, no-store"
        return response


class BriefView(OrderFilesView):
    def get(self, request, pk):
        response = Response({"text": brief(self.order(pk))})
        response["Cache-Control"] = "private, no-store"
        return response
