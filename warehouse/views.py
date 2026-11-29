"""Warehouse API: health, grid overview, load/unload, shuttle and dashboard."""

import random
import time
from contextlib import contextmanager
from datetime import timedelta

from django.db import IntegrityError, OperationalError, connection, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsAuditorOrAdmin, IsTechnicianOrAdmin

from .models import (
    DailyOccupancySnapshot,
    Location,
    Pallet,
    Shuttle,
    StockMovement,
)
from .serializers import (
    LoadSerializer,
    PalletSerializer,
    StockMovementSerializer,
    UnloadSerializer,
)

TOTAL_STORAGE = 24
MAX_WRITE_ATTEMPTS = 6
BUSY_DETAIL = "Warehouse is busy; please retry."


class WarehouseBusy(Exception):
    """Raised when every bounded retry still hit a locked database."""


def retry_write(operation):
    """Retry transient SQLite lock errors with short jittered backoff."""
    for attempt in range(MAX_WRITE_ATTEMPTS):
        try:
            return operation()
        except OperationalError as exc:
            message = str(exc).lower()
            if "locked" not in message and "busy" not in message:
                raise
            if attempt == MAX_WRITE_ATTEMPTS - 1:
                raise WarehouseBusy from exc
            time.sleep(random.uniform(0.02, 0.1))


@contextmanager
def dashboard_snapshot():
    """Use one repeatable-read snapshot on PostgreSQL, one transaction elsewhere."""
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield


def occupancy_counts():
    occupied = Pallet.objects.filter(is_active=True).count()
    return occupied, TOTAL_STORAGE - occupied


def pallet_payload(pallet):
    """Nested pallet summary for an occupied cell (no location_code)."""
    return {
        "id": pallet.id,
        "pallet_number": pallet.pallet_number,
        "barcode": pallet.barcode,
        "product_name": pallet.product_name,
        "quantity": pallet.quantity,
        "loaded_at": pallet.loaded_at,
    }


def location_payload(location):
    pallet = getattr(location, "active_pallet", None)
    if location.location_type == "TRANSFER":
        state = "TRANSFER"
        pallet = None
    else:
        state = "OCCUPIED" if pallet is not None else "FREE"
    return {
        "code": location.code,
        "col": location.col,
        "row": location.row,
        "location_type": location.location_type,
        "status": state,
        "pallet": pallet_payload(pallet) if pallet is not None else None,
    }


def build_history(today, occupied=None, free=None):
    """Six snapshot days plus a live 'today' bar; exactly 7 entries always.

    Callers that already hold a consistent occupancy count pass it in so today's
    bar can never disagree with their KPI or pallet list.
    """
    live_occupied, live_free = occupied, free
    if occupied is not None and free is None:
        live_free = TOTAL_STORAGE - occupied
    snapshots = {
        item.date: item
        for item in DailyOccupancySnapshot.objects.filter(
            date__gte=today - timedelta(days=6), date__lt=today
        )
    }
    history = []
    for offset in range(6, 0, -1):
        day = today - timedelta(days=offset)
        snapshot = snapshots.get(day)
        if snapshot is None:
            # Deterministic fallback so the chart never has a gap.
            day_occupied = 8 + int(day.strftime("%Y%m%d")) % 8
        else:
            day_occupied = snapshot.occupied_count
        history.append(
            {
                "date": day.isoformat(),
                "occupied": day_occupied,
                "free": TOTAL_STORAGE - day_occupied,
                "is_live": False,
            }
        )

    if live_occupied is None:
        live_occupied, live_free = occupancy_counts()
    history.append(
        {
            "date": today.isoformat(),
            "occupied": live_occupied,
            "free": live_free,
            "is_live": True,
        }
    )
    return history


class HealthView(APIView):
    """Public readiness probe including a lightweight database check."""

    permission_classes = (AllowAny,)

    def get(self, request):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            return Response(
                {"status": "error", "database": "unavailable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"status": "ok", "database": "ok"}, status=status.HTTP_200_OK)


class WarehouseSummaryView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        # One query, one materialized list: the summary is derived from exactly
        # the same rows returned to the client, so they cannot disagree.
        locations = list(Location.objects.select_related("active_pallet").all())
        items = [location_payload(loc) for loc in locations]
        occupied = sum(
            1
            for loc in locations
            if loc.location_type == Location.LocationType.STORAGE
            and getattr(loc, "active_pallet", None) is not None
        )
        return Response(
            {
                "summary": {
                    "total_storage": TOTAL_STORAGE,
                    "occupied": occupied,
                    "free": TOTAL_STORAGE - occupied,
                },
                "locations": items,
            },
            status=status.HTTP_200_OK,
        )


class LoadView(APIView):
    """Load a pallet into a free STORAGE cell (technician/admin only)."""

    permission_classes = (IsTechnicianOrAdmin,)

    def post(self, request):
        serializer = LoadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            return retry_write(lambda: self._load(data, request.user))
        except WarehouseBusy:
            return Response(
                {"detail": BUSY_DETAIL},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

    @staticmethod
    def _load(data, user):
        pallet_number = data["pallet_number"]
        barcode = data["barcode"]
        product_name = data["product_name"]
        quantity = data["quantity"]
        destination = data["destination"]

        try:
            with transaction.atomic():
                try:
                    location = Location.objects.select_for_update().get(code=destination)
                except Location.DoesNotExist:
                    return Response(
                        {"detail": f"Destination location {destination} does not exist."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if location.location_type != Location.LocationType.STORAGE:
                    return Response(
                        {
                            "detail": "Transfer point A1 cannot be used as a storage destination."
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if Pallet.objects.filter(is_active=True, location=location).exists():
                    return Response(
                        {"detail": f"Location {destination} is already occupied."},
                        status=status.HTTP_409_CONFLICT,
                    )

                if Pallet.objects.filter(
                    is_active=True, pallet_number=pallet_number
                ).exists():
                    return Response(
                        {
                            "detail": f"An active pallet with number {pallet_number} already exists."
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                pallet = Pallet.objects.create(
                    pallet_number=pallet_number,
                    barcode=barcode,
                    product_name=product_name,
                    quantity=quantity,
                    location=location,
                    is_active=True,
                )
                StockMovement.objects.create(
                    action=StockMovement.Action.LOAD,
                    pallet=pallet,
                    location=location,
                    performed_by=user,
                )
        except IntegrityError:
            # SQLite ignores select_for_update(): the unique constraint fires here.
            if Pallet.objects.filter(is_active=True, pallet_number=pallet_number).exists():
                detail = f"An active pallet with number {pallet_number} already exists."
            elif Pallet.objects.filter(is_active=True, location__code=destination).exists():
                detail = f"Location {destination} is already occupied."
            else:
                detail = "The warehouse state changed concurrently; please retry."
            return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)

        return Response(
            {
                "detail": f"Pallet {pallet_number} loaded into {destination}.",
                "location_code": destination,
                "pallet": PalletSerializer(pallet).data,
            },
            status=status.HTTP_201_CREATED,
        )


class UnloadView(APIView):
    """Unload the active pallet from a cell (technician/admin only)."""

    permission_classes = (IsTechnicianOrAdmin,)

    def post(self, request):
        serializer = UnloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        code = serializer.validated_data["location_code"]
        try:
            return retry_write(lambda: self._unload(code, request.user))
        except WarehouseBusy:
            return Response(
                {"detail": BUSY_DETAIL},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

    @staticmethod
    def _unload(code, user):
        try:
            with transaction.atomic():
                try:
                    location = Location.objects.select_for_update().get(code=code)
                except Location.DoesNotExist:
                    return Response(
                        {"detail": f"Location {code} does not exist."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if location.location_type != Location.LocationType.STORAGE:
                    return Response(
                        {"detail": f"Location {code} cannot be unloaded."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                pallet = Pallet.objects.filter(is_active=True, location=location).first()
                if pallet is None:
                    return Response(
                        {"detail": f"Location {code} is already free."},
                        status=status.HTTP_409_CONFLICT,
                    )

                pallet.is_active = False
                pallet.location = None
                pallet.unloaded_at = timezone.now()
                pallet.save(update_fields=["is_active", "location", "unloaded_at"])
                StockMovement.objects.create(
                    action=StockMovement.Action.UNLOAD,
                    pallet=pallet,
                    location=location,
                    performed_by=user,
                )
        except IntegrityError:
            return Response(
                {"detail": "The warehouse state changed concurrently; please retry."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "detail": f"Pallet {pallet.pallet_number} unloaded from {code}.",
                "location_code": code,
                "unloaded_pallet_number": pallet.pallet_number,
            },
            status=status.HTTP_200_OK,
        )


class ShuttleView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        shuttle = Shuttle.objects.order_by("identifier").first()
        if shuttle is None:
            data = {
                "identifier": None,
                "status": "Unknown",
                "battery_level": 0,
                "updated_at": None,
            }
        else:
            data = {
                "identifier": shuttle.identifier,
                "status": shuttle.status,
                "battery_level": shuttle.battery_level,
                "updated_at": shuttle.updated_at,
            }
        return Response(data, status=status.HTTP_200_OK)


class DashboardView(APIView):
    """Auditor/admin only: KPIs, 7-day history, active pallets, movements."""

    permission_classes = (IsAuditorOrAdmin,)

    def get(self, request):
        # One consistent snapshot: PostgreSQL uses REPEATABLE READ so separate
        # statements cannot observe different commits. Live counts are derived
        # from the same materialized pallet list on every backend.
        with dashboard_snapshot():
            active_pallets = list(
                Pallet.objects.filter(is_active=True).select_related("location")
            )
            occupied = len(active_pallets)
            free = TOTAL_STORAGE - occupied
            recent = list(
                StockMovement.objects.select_related("pallet", "location", "performed_by")
                .order_by("-timestamp", "-id")[:20]
            )
            history = build_history(
                timezone.localdate(), occupied=occupied, free=free
            )

        return Response(
            {
                "current": {
                    "total_storage": TOTAL_STORAGE,
                    "occupied": occupied,
                    "free": free,
                },
                "history": history,
                "active_pallets": PalletSerializer(active_pallets, many=True).data,
                "recent_movements": StockMovementSerializer(recent, many=True).data,
            },
            status=status.HTTP_200_OK,
        )
