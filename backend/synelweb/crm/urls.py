from django.urls import path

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
    path("push/", PushView.as_view(), name="crm-push"),
    path("push/test/", PushTestView.as_view(), name="crm-push-test"),
    path("media/document-url/", DocumentUrlView.as_view(), name="crm-document-url"),
]
