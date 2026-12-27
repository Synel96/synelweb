from django.contrib import admin
from django.utils.html import format_html

from . import checkout, sources
from .models import Payment

GIVEN = ("title", "description", "amount", "customer_name", "customer_email", "expires_at")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """Asking a Synelweb customer for money. Those of the Merengő orders are only listed here."""

    list_display = ("title", "customer_name", "amount", "status", "source", "live", "created_at", "paid_at")
    list_filter = ("status", "source", "live")
    search_fields = ("title", "customer_name", "customer_email", "intent_id")
    actions = ["withdraw"]

    def get_fields(self, request, obj=None):
        return GIVEN if obj is None else ("pay_link", "status", *GIVEN, "paid_at", "live", "intent_id")

    def get_readonly_fields(self, request, obj=None):
        # What the customer was asked for does not change: withdraw it, and make another.
        return () if obj is None else self.get_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "amount" and field:
            field.min_value = 175
            field.widget.attrs["min"] = 175
        return field

    @admin.display(description="Fizetési link")
    def pay_link(self, obj):
        url = sources.link(obj)
        if not url:
            return "Még nincs fizetőoldal (SYNELWEB_PAYMENT_PAGE)."
        return format_html('<a href="{0}" target="_blank" rel="noopener">{0}</a>', url)

    @admin.action(description="Visszavonás (ami még nincs kifizetve)", permissions=["change"])
    def withdraw(self, request, queryset):
        # A Merengő order is withdrawn on its own page, together with its offer.
        checkout.cancel(queryset.filter(source=Payment.Source.SYNELWEB))
