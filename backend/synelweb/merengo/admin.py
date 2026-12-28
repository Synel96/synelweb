from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.defaultfilters import linebreaksbr
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from . import storage
from .cleanup import delete_files
from .emails import billing_lines
from .models import Order, OrderFile, Withdrawal
from .prices import price_text


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("number", "name", "occasion", "scene", "needed_by", "status", "submitted_at", "file_count")
    list_filter = ("status", "occasion", "scene", "reference")
    search_fields = ("name", "email", "phone", "recipient")
    date_hierarchy = "submitted_at"
    fieldsets = (
        (None, {"fields": ("number", "status", "occasion", "needed_by", "recipient")}),
        (
            "Ár és fizetés",
            {
                "fields": (
                    "price_shown",
                    "billing_shown",
                    "payment",
                    "early_start",
                    "final_price",
                    "work_days",
                    "offered_at",
                    "paid_at",
                    "invoiced_at",
                )
            },
        ),
        ("Kapcsolat", {"fields": ("name", "email", "phone", "language")}),
        ("Fő helyszín", {"fields": ("scene", "scene_idea", "scene_title", "scene_music")}),
        ("Az emlék", {"fields": ("places_list", "figures_list", "letter", "card", "files_list")}),
        (
            "Adatkezelés",
            {"fields": ("consent", "reference", "submitted_at", "finished_at", "files_deleted_at", "extended_until", "expiry_warned_at")},
        ),
    )

    def get_readonly_fields(self, request, obj=None):
        fields = [name for _, options in self.fieldsets for name in options["fields"]]
        return [name for name in fields if name != "status"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Szám", ordering="pk")
    def number(self, obj):
        return obj.number

    @admin.display(description="Fájlok")
    def file_count(self, obj):
        return obj.files.count()

    @admin.display(description="Ár")
    def price_shown(self, obj):
        return price_text(obj.price) or "-"

    @admin.display(description="Számlázási adatok")
    def billing_shown(self, obj):
        return format_html_join(mark_safe("<br>"), "{}", [(line,) for line in billing_lines(obj)]) or "-"

    @admin.display(description="További helyszínek")
    def places_list(self, obj):
        names = dict(Order.Music.choices)
        rows = [
            (
                place["title"],
                f" (zene: {names[place['music']]})" if place.get("music") else "",
                linebreaksbr(place["story"], autoescape=True),
            )
            for place in obj.places
        ]
        return format_html("<ol>{}</ol>", format_html_join("", "<li><strong>{}</strong>{}<br>{}</li>", rows))

    @admin.display(description="Emberek és kisállatok")
    def figures_list(self, obj):
        kinds = {"person": "személy", "pet": "kisállat"}
        rows = [
            (figure["name"], kinds[figure["kind"]], linebreaksbr(figure["about"], autoescape=True))
            for figure in obj.figures
        ]
        return format_html(
            "<ol>{}</ol>", format_html_join("", "<li><strong>{}</strong> ({})<br>{}</li>", rows)
        )

    def belongs_to(self, obj, file):
        place = f"{file.place}. helyszín" if file.place else "fő helyszín"
        if file.kind == OrderFile.Kind.AUDIO:
            return f"Zene, {place}"
        if file.place:
            return place
        if file.figure and file.figure <= len(obj.figures):
            return obj.figures[file.figure - 1]["name"]
        return file.get_kind_display()

    @admin.display(description="Fájlok")
    def files_list(self, obj):
        if obj.files_deleted_at:
            return "A fájlok törölve."
        rows = [
            (
                reverse("admin:merengo_file", args=[file.pk]),
                file.name,
                self.belongs_to(obj, file),
                f"{file.size / 1024 / 1024:.1f}",
                file.note,
            )
            for file in obj.files.all()
        ]
        return format_html(
            "<ul>{}</ul>",
            format_html_join(
                "", '<li><a href="{}" target="_blank" rel="noopener">{}</a> ({}, {} MB) {}</li>', rows
            ),
        )

    def get_urls(self):
        return [
            path("files/<int:pk>/", self.admin_site.admin_view(self.open_file), name="merengo_file"),
            *super().get_urls(),
        ]

    def open_file(self, request, pk):
        """Sends a permitted user on to a private link that works for ten minutes."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        response = HttpResponseRedirect(storage.private_link(get_object_or_404(OrderFile, pk=pk)))
        response["Cache-Control"] = "no-store"
        return response

    # Deleting an order must not leave its photos behind; if Cloudinary cannot
    # be reached, the order stays as well.
    def delete_model(self, request, obj):
        delete_files(obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for order in queryset:
            self.delete_model(request, order)


@admin.register(Withdrawal)
class WithdrawalAdmin(admin.ModelAdmin):
    list_display = ("name", "contract", "email", "created_at", "receipt_sent_at")
    search_fields = ("name", "email", "contract")
    readonly_fields = ("name", "email", "contract", "note", "language", "created_at", "receipt_sent_at")

    def has_add_permission(self, request):
        return False
