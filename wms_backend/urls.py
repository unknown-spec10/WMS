"""Root URL configuration for the WMS backend."""
from django.urls import include, path

from warehouse.views import HealthView

urlpatterns = [
    path("health/", HealthView.as_view(), name="health"),
    path("api/", include("accounts.urls")),
    path("api/", include("warehouse.urls")),
]
