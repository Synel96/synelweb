from django.urls import path

from .gifts import UnlockView
from .views import FileCreateView, FileRemoveView, OrderStartView, OrderSubmitView, WithdrawalView

urlpatterns = [
    path("orders/", OrderStartView.as_view(), name="merengo-order-start"),
    path("orders/<uuid:public_id>/files/", FileCreateView.as_view(), name="merengo-file-create"),
    path(
        "orders/<uuid:public_id>/files/<int:pk>/remove/",
        FileRemoveView.as_view(),
        name="merengo-file-remove",
    ),
    path("orders/<uuid:public_id>/submit/", OrderSubmitView.as_view(), name="merengo-order-submit"),
    path("gifts/<uuid:public_id>/unlock/", UnlockView.as_view(), name="merengo-gift-unlock"),
    path("withdrawals/", WithdrawalView.as_view(), name="merengo-withdrawal"),
]
