from django.urls import path

from .views import (
    DashboardView,
    LoadView,
    ShuttleView,
    UnloadView,
    WarehouseSummaryView,
)

urlpatterns = [
    path("warehouse/", WarehouseSummaryView.as_view(), name="warehouse-summary"),
    path("pallets/load/", LoadView.as_view(), name="pallet-load"),
    path("pallets/unload/", UnloadView.as_view(), name="pallet-unload"),
    path("shuttle/", ShuttleView.as_view(), name="shuttle"),
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
]
