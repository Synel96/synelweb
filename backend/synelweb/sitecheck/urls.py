from django.urls import path

from .views import SiteCheckAPIView, SiteCheckExplainAPIView

urlpatterns = [
    path("", SiteCheckAPIView.as_view(), name="site-check"),
    path("explain/", SiteCheckExplainAPIView.as_view(), name="site-check-explain"),
]
