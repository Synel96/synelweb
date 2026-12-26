from django.urls import path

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
    path("withdrawals/", WithdrawalView.as_view(), name="merengo-withdrawal"),
]
