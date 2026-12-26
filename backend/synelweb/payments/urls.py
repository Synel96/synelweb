from django.urls import path

from .views import CheckoutView, PaymentView, webhook

urlpatterns = [
    path("webhook/", webhook, name="payment-webhook"),
    path("<uuid:public_id>/", PaymentView.as_view(), name="payment"),
    path("<uuid:public_id>/checkout/", CheckoutView.as_view(), name="payment-checkout"),
]
