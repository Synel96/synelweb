from django.utils import timezone
from rest_framework import serializers

from .models import TITLE_LENGTH, Order, OrderFile, Withdrawal
from .prices import PRICES

MAX_PLACES = 5
MAX_FIGURES = 6
# In the main scene of a finished gift; an order takes as many (MERENGO_MAX_IMAGES).
MAX_POLAROIDS = 10
MAX_NAMES = 5


class FileRequestSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=OrderFile.Kind.choices)
    name = serializers.CharField(max_length=200)
    size = serializers.IntegerField(min_value=1)


class SentFileSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    place = serializers.IntegerField(min_value=1, max_value=MAX_PLACES, required=False, allow_null=True)
    figure = serializers.IntegerField(min_value=1, max_value=MAX_FIGURES, required=False, allow_null=True)


class PlaceSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=TITLE_LENGTH)
    story = serializers.CharField(min_length=10, max_length=5_000)
    music = serializers.ChoiceField(choices=Order.Music.choices, required=False, allow_blank=True)


class FigureSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["person", "pet"])
    name = serializers.CharField(max_length=80)
    about = serializers.CharField(min_length=10, max_length=2_000)


class BillingSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=160)
    taxNumber = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    country = serializers.CharField(min_length=2, max_length=60)
    zip = serializers.CharField(min_length=2, max_length=12)
    city = serializers.CharField(min_length=2, max_length=80)
    address = serializers.CharField(min_length=3, max_length=160)


class OfferSerializer(serializers.Serializer):
    """What we write to the customer when accepting the order."""

    price = serializers.IntegerField(min_value=1, max_value=10_000_000)
    days = serializers.IntegerField(min_value=1, max_value=90)
    note = serializers.CharField(max_length=2_000, required=False, allow_blank=True, default="")


class ExtensionSerializer(serializers.Serializer):
    """Agreed on, and paid for if it costs anything, before it is recorded."""

    years = serializers.IntegerField(min_value=1, max_value=10)
    price = serializers.IntegerField(min_value=0, max_value=10_000_000)
    note = serializers.CharField(max_length=2_000, required=False, allow_blank=True, default="")
    # The end that the CRM showed, so that pressing twice does not extend it twice
    until = serializers.DateTimeField()


class GiftPhotoSerializer(serializers.Serializer):
    file = serializers.IntegerField()
    caption = serializers.CharField(max_length=300, allow_blank=True)


class GiftPlaceSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=TITLE_LENGTH)
    # The name of a 3D place on merengo.eu (components/memory/TripView.tsx): a ready one
    # or one built for this order. Empty while it is not decided.
    place = serializers.RegexField(r"^[a-z0-9-]*$", max_length=40, allow_blank=True)


class GiftSerializer(serializers.Serializer):
    """What is in a gift, as put together in the CRM."""

    # Likewise, of a theme (src/memory/themes.ts)
    scene = serializers.RegexField(r"^[a-z0-9-]*$", max_length=40, allow_blank=True)
    title = serializers.CharField(max_length=TITLE_LENGTH)
    photos = GiftPhotoSerializer(many=True, max_length=MAX_POLAROIDS)
    places = GiftPlaceSerializer(many=True, max_length=MAX_PLACES)
    letter = serializers.CharField(max_length=5_000, allow_blank=True)
    # Spelled out in some scenes: in flowers (the first one), or on the stockings
    names = serializers.ListField(child=serializers.CharField(max_length=20), max_length=MAX_NAMES)

    def validate_photos(self, photos):
        known = self.context["order"].files.filter(kind__in=OrderFile.IMAGES).values_list("pk", flat=True)
        chosen = [photo["file"] for photo in photos]
        if not set(chosen) <= set(known) or len(set(chosen)) < len(chosen):
            raise serializers.ValidationError("Az egyik kép már nincs meg.")
        return photos

    def validate_places(self, places):
        # Their music belongs to them by their number.
        if len(places) != len(self.context["order"].places):
            raise serializers.ValidationError("Minden megrendelt helyszínnek szerepelnie kell.")
        return places


class SubmitSerializer(serializers.ModelSerializer):
    neededBy = serializers.DateField(source="needed_by", required=False, allow_null=True)
    sceneIdea = serializers.CharField(
        source="scene_idea", required=False, allow_blank=True, max_length=3_000
    )
    sceneTitle = serializers.CharField(source="scene_title", max_length=TITLE_LENGTH)
    sceneMusic = serializers.ChoiceField(
        source="scene_music", choices=Order.Music.choices, required=False, allow_blank=True
    )
    places = PlaceSerializer(many=True, allow_empty=False, max_length=MAX_PLACES)
    figures = FigureSerializer(many=True, required=False, max_length=MAX_FIGURES)
    # Not required: a form opened before these were asked for can still be sent.
    billing = BillingSerializer(required=False)
    earlyStart = serializers.BooleanField(source="early_start", required=False)
    # Card is not chosen here, only by paying with it (see card.py).
    payment = serializers.ChoiceField(
        choices=[Order.Payment.TRANSFER], required=False, allow_blank=True
    )
    prices = serializers.ChoiceField(choices=list(PRICES), required=False)
    files = SentFileSerializer(many=True, allow_empty=False, max_length=200)

    class Meta:
        model = Order
        fields = [
            "name",
            "email",
            "phone",
            "occasion",
            "scene",
            "sceneIdea",
            "sceneTitle",
            "sceneMusic",
            "places",
            "figures",
            "neededBy",
            "recipient",
            "letter",
            "card",
            "billing",
            "payment",
            "earlyStart",
            "consent",
            "reference",
            "prices",
            "files",
        ]
        extra_kwargs = {
            "name": {"required": True, "allow_blank": False, "min_length": 2},
            "email": {"required": True, "allow_blank": False},
            "occasion": {"required": True, "allow_blank": False},
            "scene": {"required": True, "allow_blank": False},
            "letter": {"max_length": 5_000},
            "consent": {"required": True},
        }

    def validate_consent(self, value):
        if value is not True:
            raise serializers.ValidationError("Consent to the privacy notice is required.")
        return value

    def validate(self, attrs):
        if attrs["scene"] != Order.Scene.CUSTOM:
            attrs["scene_idea"] = ""
        elif len(attrs.get("scene_idea", "")) < 10:
            raise serializers.ValidationError({"sceneIdea": ["Describe the scene."]})
        return attrs

    def validate_neededBy(self, value):
        if value and value < timezone.now().date():
            raise serializers.ValidationError("The date is in the past.")
        return value


class WithdrawalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Withdrawal
        fields = ["name", "email", "contract", "note"]
        extra_kwargs = {"name": {"min_length": 2}, "note": {"max_length": 2_000}}
