from django.urls import path

from merengo.crm import FileLinkView, FilePreviewView
from merengo.gifts import CardView, DeliverView, GiftView, PasswordView
from merengo.offers import DeleteView, ExtensionView, InvoiceView, OfferView, PaidView
from merengo.package import BriefView, PackageView

from .audit import LogView
from .team import TeamView
from .users import InviteAcceptView, InviteCreateView, InviteDeleteView, UsersView, UserUpdateView
from .views import (
    DataView,
    DocumentUrlView,
    LoginView,
    LogoutView,
    PushTestView,
    PushView,
    SessionView,
    SyncView,
    UploadSignatureView,
)

urlpatterns = [
    path("auth/me/", SessionView.as_view(), name="crm-session"),
    path("auth/login/", LoginView.as_view(), name="crm-login"),
    path("auth/logout/", LogoutView.as_view(), name="crm-logout"),
    path("data/", DataView.as_view(), name="crm-data"),
    path("sync/", SyncView.as_view(), name="crm-sync"),
    path("media/sign/", UploadSignatureView.as_view(), name="crm-media-sign"),
    path("users/", UsersView.as_view(), name="crm-users"),
    path("users/invite/", InviteCreateView.as_view(), name="crm-invite-create"),
    path("users/invites/<int:pk>/", InviteDeleteView.as_view(), name="crm-invite-delete"),
    path("users/<int:pk>/", UserUpdateView.as_view(), name="crm-user"),
    path("invite/<str:token>/", InviteAcceptView.as_view(), name="crm-invite"),
    path("team/", TeamView.as_view(), name="crm-team"),
    path("log/", LogView.as_view(), name="crm-log"),
    path("push/", PushView.as_view(), name="crm-push"),
    path("push/test/", PushTestView.as_view(), name="crm-push-test"),
    path("media/document-url/", DocumentUrlView.as_view(), name="crm-document-url"),
    path("merengo/files/<int:pk>/link/", FileLinkView.as_view(), name="crm-merengo-link"),
    path("merengo/files/<int:pk>/preview/", FilePreviewView.as_view(), name="crm-merengo-preview"),
    path("merengo/orders/<int:pk>/package/", PackageView.as_view(), name="crm-merengo-package"),
    path("merengo/orders/<int:pk>/brief/", BriefView.as_view(), name="crm-merengo-brief"),
    path("merengo/orders/<int:pk>/offer/", OfferView.as_view(), name="crm-merengo-offer"),
    path("merengo/orders/<int:pk>/gift/", GiftView.as_view(), name="crm-merengo-gift"),
    path("merengo/orders/<int:pk>/card/", CardView.as_view(), name="crm-merengo-card"),
    path("merengo/orders/<int:pk>/deliver/", DeliverView.as_view(), name="crm-merengo-deliver"),
    path("merengo/orders/<int:pk>/password/", PasswordView.as_view(), name="crm-merengo-password"),
    path("merengo/orders/<int:pk>/paid/", PaidView.as_view(), name="crm-merengo-paid"),
    path("merengo/orders/<int:pk>/extension/", ExtensionView.as_view(), name="crm-merengo-extension"),
    path("merengo/orders/<int:pk>/delete/", DeleteView.as_view(), name="crm-merengo-delete"),
    path("merengo/orders/<int:pk>/invoice/", InvoiceView.as_view(), name="crm-merengo-invoice"),
]
