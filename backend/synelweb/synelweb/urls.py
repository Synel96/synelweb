"""
URL configuration for synelweb project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path,include
from rest_framework import permissions
from drf_yasg.views import get_schema_view
from drf_yasg import openapi
from django.conf import settings
from django.conf.urls.static import static
from crm.throttles import limited_login
from packages.views import ExchangeRateAPIView, PackageListAPIView
from projects.views import ProjectListAPIView
from review.views import ReviewCreateListAPIView
from certificates.views import CertificateListAPIView

schema_view = get_schema_view(
    openapi.Info(
        title="Synelweb API",
        default_version="v1",
        description="API documentation for the Synelweb project",
        terms_of_service="https://www.google.com/policies/terms/",
        contact=openapi.Contact(email="contact@synelweb.local"),
        license=openapi.License(name="BSD License"),
    ),
    public=True,
    permission_classes=(permissions.AllowAny,),
)

urlpatterns = [
    path("admin/login/", limited_login(admin.site.login)),
    path("admin/", admin.site.urls),
    path("packages/",include("packages.urls")),
    path("review/",include("review.urls")),
    path("projects/",include("projects.urls")),
    path("blog/",include("blog.urls")),
    # New frontend contract aliases.
    path("api/services/", PackageListAPIView.as_view(), name="api-services"),
    path("api/projects/", ProjectListAPIView.as_view(), name="api-projects"),
    path("api/reviews/", ReviewCreateListAPIView.as_view(), name="api-reviews"),
    path("api/quote-requests/", include("quotes.urls")),
    path("api/exchange-rates/", ExchangeRateAPIView.as_view(), name="api-exchange-rates"),
    path("api/certificates/", CertificateListAPIView.as_view(), name="api-certificates"),
    path("api/site-check/", include("sitecheck.urls")),
    path("api/assistant/", include("assistant.urls")),
    # Orders from merengo.eu.
    path("api/merengo/", include("merengo.urls")),
    # Paying by card, through Stripe.
    path("api/payments/", include("payments.urls")),
    # The CRM (app.synelweb.hu): sign-in and content management.
    path("crm-api/", include("crm.urls")),
]

# The description of the API, for development only.
if settings.DEBUG:
    urlpatterns += [
        path("swagger/", schema_view.with_ui("swagger", cache_timeout=0), name="schema-swagger-ui"),
        path("redoc/", schema_view.with_ui("redoc", cache_timeout=0), name="schema-redoc"),
    ]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)