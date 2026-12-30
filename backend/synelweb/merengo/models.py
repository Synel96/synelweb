import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import passwords
from .translations import Language


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


TITLE_LENGTH = 40
# Places beyond the main scene that the price includes; merengo.eu says the same.
PLACES_INCLUDED = 2
# Likewise; it depends on the price list (prices.py) that the order was sent in with.
FIRST_PRICES = "2026-12"
FIGURES_INCLUDED = {
    FIRST_PRICES: {"person": 2, "pet": 1},
    "2027-01": {"person": 2, "pet": 0},
    "2027-01b": {"person": 2, "pet": 0},
    "2027-01c": {"person": 2, "pet": 0},
}


# How long a finished memory stays online, and how long before its end we have to write.
ONLINE_YEARS = 2
NOTICE = timedelta(days=30)


def years_after(at, years):
    try:
        return at.replace(year=at.year + years)
    except ValueError:  # 29 February
        return at.replace(year=at.year + years, month=3, day=1)


class Order(models.Model):
    """An order from merengo.eu, placed without an account.

    It starts as a draft, so files can be uploaded to it; whoever started it
    holds its token (only a hash is kept here). Sending it in fills in the rest.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Félbehagyott"
        NEW = "new", "Új"
        AWAITING = "awaiting", "Fizetésre vár"
        PAID = "paid", "Fizetve"
        IN_PROGRESS = "in_progress", "Készül"
        DELIVERED = "delivered", "Átadva"
        CANCELLED = "cancelled", "Lemondva"

    class Occasion(models.TextChoices):
        VALENTINE = "valentin", "Valentin-nap"
        WOMENS_DAY = "nonap", "Nőnap"
        MOTHERS_DAY = "anyaknapja", "Anyák napja"
        ANNIVERSARY = "evfordulo", "Évforduló"
        BIRTHDAY = "szuletesnap", "Születésnap"
        NAME_DAY = "nevnap", "Névnap"
        CHRISTMAS = "karacsony", "Karácsony"
        OTHER = "egyeb", "Más alkalom"

    class Scene(models.TextChoices):
        """The main scene: a ready one (the sample ids on merengo.eu), or their own."""

        ROSE_GARDEN = "rozsakert", "Rózsakert"
        CHERRY_TREE = "valentin", "Cseresznyefa"
        PAVILION = "evfordulo", "Lugas a tónál"
        ARBOUR = "lugas", "Fényfüzéres lugas"
        CAKE = "szuletesnap", "Születésnapi torta"
        GARDEN_PARTY = "kertibuli", "Esti kerti buli"
        BUBBLE_MEADOW = "anyaknapja", "Buborékos rét"
        KITCHEN = "konyha", "Anya konyhája"
        FLOWER_WAGON = "nevnap", "Virágos szekér"
        FLOWER_SHOP = "viragbolt", "Virágbolt"
        HEROINE = "hosno", "Szuperhősnő a tetőn"
        TULIP_FIELD = "tulipan", "Tulipánmező"
        FIRESIDE = "kandallo", "Karácsonyi kandalló"
        CHRISTMAS_TREE = "karacsony", "Karácsonyfa"
        CUSTOM = "egyedi", "Egyedi helyszín (felárral)"

    class Card(models.TextChoices):
        """The decorated QR code card (scripts/qr-card.mjs of merengo.eu draws them)."""

        VALENTINE = "valentin", "Valentin-nap"
        WOMENS_DAY = "nonap", "Nőnap"
        MOTHERS_DAY = "anyaknapja", "Anyák napja"
        ANNIVERSARY = "evfordulo", "Évforduló"
        WEDDING = "hazassag", "Házassági évforduló"
        BIRTHDAY = "szuletesnap", "Születésnap"
        NAME_DAY = "nevnap", "Névnap"
        CHRISTMAS = "karacsony", "Karácsony"
        OTHER = "egyeb", "Bármilyen alkalom"

    class Music(models.TextChoices):
        """Royalty-free music offered on merengo.eu (src/music.ts, scripts/music.py there)."""

        FIRST_DANCE = "elso-tanc", "Első tánc"
        FOREVER = "orokke", "Örökké"
        HOMEWARD = "hazafele", "Hazafelé"
        SUNSHINE = "napfeny", "Napfény"
        EVENING_LIGHTS = "esti-fenyek", "Esti fények"
        UNDER_STARS = "csillagok-alatt", "Csillagok alatt"
        EVENING_BAR = "bar-jazz", "Esti bár"
        TWO_OF_US = "kettesben", "Kettesben"
        CAFE = "kavezo", "Kávézó"
        DOWNTOWN = "belvarosi-seta", "Belvárosi séta"
        JOPLIN = "joplin-entertainer", "Joplin: The Entertainer"
        SAINTS = "saints", "When the Saints Go Marching In"
        PROMISE = "igeret", "Ígéret"
        BUTTERFLIES = "pillangok", "Pillangók"
        BACH = "bach-preludium", "Bach: C-dúr prelúdium"
        SATIE = "satie-gymnopedie", "Satie: Gymnopédie"
        PACHELBEL = "pachelbel-kanon", "Pachelbel: Kánon"
        WAGNER = "wagner-naszkorus", "Wagner: Nászkórus"
        CELLO_SUITE = "bach-cselloszvit", "Bach: G-dúr csellószvit"
        BLUE_DANUBE = "strauss-keringo", "Strauss: Kék Duna keringő"
        MOONLIGHT = "beethoven-holdfeny", "Beethoven: Holdfény szonáta"
        JOY = "beethoven-oromoda", "Beethoven: Örömóda"
        BIRTHDAY = "szuletesnapi", "Boldog születésnapot"
        LULLABY = "brahms-bolcsodal", "Brahms: Bölcsődal"
        SPRING = "vivaldi-tavasz", "Vivaldi: Tavasz"
        ELISE = "beethoven-elise", "Beethoven: Für Elise"
        MORNING = "grieg-reggel", "Grieg: Reggeli hangulat"
        LARGO = "dvorak-largo", "Dvořák: Largo"
        GREENSLEEVES = "greensleeves", "Greensleeves"
        AMAZING_GRACE = "amazing-grace", "Amazing Grace"
        JINGLE_BELLS = "jingle-bells", "Jingle Bells"
        SILENT_NIGHT = "csendes-ej", "Csendes éj"

    class Payment(models.TextChoices):
        TRANSFER = "transfer", "Banki átutalás"
        CARD = "card", "Bankkártya"

    FINISHED = (Status.DELIVERED, Status.CANCELLED)

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    token_hash = models.CharField(max_length=64, editable=False)
    status = models.CharField(
        "Állapot", max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    # Every upload permission given out, also for files removed since.
    uploads_signed = models.PositiveIntegerField(default=0, editable=False)

    name = models.CharField("Név", max_length=120, blank=True)
    # Of the site they ordered on: we write to them in it.
    language = models.CharField("Nyelv", max_length=2, choices=Language.choices, default=Language.HU)
    email = models.EmailField("E-mail", blank=True)
    phone = models.CharField("Telefon", max_length=40, blank=True)
    occasion = models.CharField("Alkalom", max_length=12, choices=Occasion.choices, blank=True)
    scene = models.CharField("Fő helyszín", max_length=12, choices=Scene.choices, blank=True)
    scene_idea = models.TextField("Az egyedi helyszín", blank=True)
    # The words that float above the main scene, as each place has its own.
    scene_title = models.CharField("Felirat a fő helyszín felett", max_length=TITLE_LENGTH, blank=True)
    scene_music = models.CharField(
        "Jogdíjmentes zene a fő helyszínre", max_length=24, choices=Music.choices, blank=True
    )
    # [{title, story, music?}], music being royalty-free, as above
    places = models.JSONField("További helyszínek", default=list, blank=True)
    # Whom to build in 3D, if anyone: [{kind: person | pet, name, about}]
    figures = models.JSONField("Emberek és kisállatok", default=list, blank=True)
    needed_by = models.DateField("Mikorra kell", null=True, blank=True)
    recipient = models.CharField("Kinek szól", max_length=200, blank=True)
    letter = models.TextField("A levél szövege", blank=True)
    card = models.CharField("QR-kártya", max_length=12, choices=Card.choices, blank=True)
    # What the customer was shown (see prices.py): {list, lines: [{name, amount}], total, atLeast}
    price = models.JSONField("Ár", default=dict, blank=True)
    # {name, taxNumber (of a company, else empty), country, zip, city, address}
    billing = models.JSONField("Számlázási adatok", default=dict, blank=True)
    payment = models.CharField("Fizetés", max_length=12, choices=Payment.choices, blank=True)
    # They asked us to start before the 14 days for withdrawing are over.
    early_start = models.BooleanField("Azonnal kezdhetjük", default=False)

    # What we offered when accepting the order (see offers.py). Paying it makes the contract.
    final_price = models.PositiveIntegerField("Végleges ár", null=True, blank=True)
    work_days = models.PositiveSmallIntegerField("Munkanapok a fizetés után", null=True, blank=True)
    offered_at = models.DateTimeField("Elfogadó levél elküldve", null=True, blank=True)
    paid_at = models.DateTimeField("Kifizetve", null=True, blank=True)
    # Sent from the CRM, or noted there by hand; it reminds us of it from the payment on.
    invoiced_at = models.DateTimeField("Számla elküldve", null=True, blank=True)

    consent = models.BooleanField("Adatkezelési hozzájárulás", default=False)

    reference = models.BooleanField("Referenciaként megmutatható", default=False)

    created_at = models.DateTimeField("Elkezdve", auto_now_add=True)
    submitted_at = models.DateTimeField("Beérkezett", null=True, blank=True)
    finished_at = models.DateTimeField("Lezárva", null=True, blank=True)
    files_deleted_at = models.DateTimeField("Fájlok törölve", null=True, blank=True)
    # Later than the two years, if they asked for more; and the letter saying that
    # the end is near (see expiry.py)
    extended_until = models.DateTimeField("Meghosszabbítva eddig", null=True, blank=True)
    expiry_warned_at = models.DateTimeField("Lejárati levél elküldve", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Rendelés"
        verbose_name_plural = "Rendelések"

    def __str__(self):
        return f"{self.name or 'Névtelen'} – {self.get_occasion_display() or 'félbehagyott'}"

    @property
    def number(self):
        """What the customer and we call it by."""
        return f"M-{1000 + self.pk}"

    @property
    def figures_included(self):
        # The first orders were saved without the name of their list.
        return FIGURES_INCLUDED[self.price.get("list", FIRST_PRICES)]

    def extras(self):
        """What costs extra, in words."""
        extras = []
        if self.scene == self.Scene.CUSTOM:
            extras.append("egyedi fő helyszín")
        if len(self.places) > PLACES_INCLUDED:
            extras.append(f"{len(self.places) - PLACES_INCLUDED} helyszín")
        for kind, name in (("person", "személy"), ("pet", "kisállat")):
            count = sum(figure["kind"] == kind for figure in self.figures) - self.figures_included[kind]
            if count > 0:
                extras.append(f"{count} {name}")
        return extras

    @classmethod
    def start(cls):
        """A new draft and the token that its owner needs for everything after."""
        token = secrets.token_urlsafe(32)
        return cls.objects.create(token_hash=_hash(token)), token

    def owned_by(self, token):
        return isinstance(token, str) and constant_time_compare(self.token_hash, _hash(token))

    def online_until(self):
        """Until when the finished memory has to be there; None if it is not handed over.

        Two years or what it was extended to, but never less than 30 days after the
        letter about the end: that is what the terms on merengo.eu promise.
        """
        if self.status != self.Status.DELIVERED or self.finished_at is None:
            return None
        ends = [years_after(self.finished_at, ONLINE_YEARS)]
        if self.extended_until:
            ends.append(self.extended_until)
        if self.expiry_warned_at:
            ends.append(self.expiry_warned_at + NOTICE)
        return max(ends)

    def extend(self, years):
        """From its end, or from today if that has passed. There will be a new letter before the new end."""
        self.extended_until = years_after(max(self.online_until(), timezone.now()), years)
        self.expiry_warned_at = None

    def save(self, *args, **kwargs):
        # The files are deleted a while after this (see cleanup.py).
        if self.status not in self.FINISHED:
            self.finished_at = self.expiry_warned_at = None
        elif self.finished_at is None:
            self.finished_at = timezone.now()
        super().save(*args, **kwargs)


class OrderFile(models.Model):
    """A photo or a song of an order: private at Cloudinary, only listed here."""

    class Kind(models.TextChoices):
        MEMORY = "memory", "Emlékkép a fő helyszínre"
        PLACE = "place", "Kép egy helyszínről"
        MODEL = "model", "Kép emberről, állatról"
        AUDIO = "audio", "Zene"

    IMAGES = (Kind.MEMORY, Kind.PLACE, Kind.MODEL)

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="files")
    kind = models.CharField("Típus", max_length=6, choices=Kind.choices)
    cloud_id = models.CharField(max_length=200, unique=True, editable=False)
    name = models.CharField("Fájlnév", max_length=200)
    note = models.CharField("Megjegyzés", max_length=300, blank=True)
    # Which of the places of the order it belongs to, from 1. Music without one is
    # for the main scene.
    place = models.PositiveSmallIntegerField("Helyszín", null=True, blank=True)
    # Likewise, which of the figures.
    figure = models.PositiveSmallIntegerField("Szereplő", null=True, blank=True)
    # Known once Cloudinary has confirmed the file, when the order is sent in.
    format = models.CharField("Formátum", max_length=10, blank=True)
    size = models.PositiveBigIntegerField("Méret", default=0)

    class Meta:
        ordering = ["id"]
        verbose_name = "Fájl"
        verbose_name_plural = "Fájlok"

    def __str__(self):
        return self.name


class Gift(models.Model):
    """The finished memory, at its own address, and the password that opens it.

    The password is kept readable, so that we can tell it again to a customer
    who has lost it.
    """

    class Result(models.TextChoices):
        RIGHT = "right"
        WRONG = "wrong"
        LOCKED = "locked"

    # Wrong guesses in a day, from everybody together
    TRIES = 30
    TRIES_PERIOD = timedelta(days=1)

    # The end of its address on merengo.eu, like "m-1007-x7k2": known once the work is finished
    # and its link is given in the CRM. In no way a secret.
    slug = models.SlugField("Cím", max_length=40, null=True, unique=True, editable=False)
    # What is in it lies encrypted on merengo.eu. This opens it, and is given out for the
    # password only; with this row deleted, nobody can read it any more.
    key = models.CharField(max_length=43, blank=True, editable=False)
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="gift")
    sent_at = models.DateTimeField("Átadó levél elküldve", null=True, blank=True)
    password = models.CharField("Jelszó", max_length=40)
    changed_at = models.DateTimeField("Jelszó ideje")
    wrong_tries = models.PositiveSmallIntegerField("Hibás próbálkozások", default=0)
    first_wrong_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField("Létrehozva", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Ajándék"
        verbose_name_plural = "Ajándékok"

    def __str__(self):
        return self.slug or str(self.order)

    @property
    def url(self):
        page = {"hu": "ajandek", "en": "en/gift", "de": "de/geschenk"}[self.order.language]
        return f"{settings.MERENGO_SITE_URL}/{page}/{self.slug}"

    @property
    def link(self):
        """As it was given in the CRM: the address, and the key after the #. Never for the customer."""
        return f"{self.url}#{self.key}" if self.slug else ""

    def renew(self):
        """A new password; the old one stops working, and the guesses start again."""
        self.password = passwords.generate()
        self.changed_at = timezone.now()
        self.wrong_tries, self.first_wrong_at = 0, None
        self.save()

    def locked_until(self):
        """When the next guess is allowed, or None if it is allowed now."""
        if self.wrong_tries < self.TRIES or self.first_wrong_at is None:
            return None
        end = self.first_wrong_at + self.TRIES_PERIOD
        return end if end > timezone.now() else None

    def try_password(self, typed):
        if self.locked_until():
            return self.Result.LOCKED
        if constant_time_compare(passwords.plain(typed), passwords.plain(self.password)):
            return self.Result.RIGHT
        now = timezone.now()
        if self.first_wrong_at is None or self.first_wrong_at + self.TRIES_PERIOD <= now:
            self.wrong_tries, self.first_wrong_at = 0, now
        self.wrong_tries += 1
        self.save(update_fields=["wrong_tries", "first_wrong_at"])
        return self.Result.WRONG


class Withdrawal(models.Model):
    """A consumer withdrawing from the contract at merengo.eu/elallas.

    Decree 45/2014. (II. 26.) section 22 asks for this function, and for a receipt
    with the statement and the time it was sent.
    """

    name = models.CharField("Név", max_length=120)
    email = models.EmailField("E-mail")
    # As they typed it: the number of the order, or when they placed it.
    contract = models.CharField("Melyik rendelés", max_length=200)
    note = models.TextField("Megjegyzés", blank=True)
    language = models.CharField("Nyelv", max_length=2, choices=Language.choices, default=Language.HU)
    created_at = models.DateTimeField("Beküldve", auto_now_add=True)
    receipt_sent_at = models.DateTimeField("Igazolás elküldve", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Elállás"
        verbose_name_plural = "Elállások"

    def __str__(self):
        return f"{self.name} – {self.contract}"
