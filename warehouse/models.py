from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q, Value


class Location(models.Model):
    """One of the 25 grid cells: A1..E5. A1 is the transfer point."""

    class LocationType(models.TextChoices):
        TRANSFER = "TRANSFER", "Transfer"
        STORAGE = "STORAGE", "Storage"

    code = models.CharField(max_length=2, unique=True)
    col = models.CharField(max_length=1)
    row = models.PositiveSmallIntegerField()
    location_type = models.CharField(max_length=16, choices=LocationType.choices)

    class Meta:
        ordering = ("code",)

    def __str__(self):
        return self.code


class Pallet(models.Model):
    """A pallet is active while it occupies a location; unloading soft-retires it."""

    pallet_number = models.CharField(max_length=64)
    barcode = models.CharField(max_length=64)
    product_name = models.CharField(max_length=255)
    quantity = models.PositiveIntegerField()
    location = models.OneToOneField(
        Location,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="active_pallet",
    )
    is_active = models.BooleanField(default=True)
    loaded_at = models.DateTimeField(auto_now_add=True)
    unloaded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-loaded_at", "-id")
        constraints = [
            # A pallet number may be reused only after the old pallet is unloaded.
            models.UniqueConstraint(
                fields=["pallet_number"],
                condition=models.Q(is_active=True),
                name="unique_active_pallet_number",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name="pallet_quantity_gte_1",
            ),
        ]

    def clean(self):
        super().clean()
        if self.is_active:
            if (
                self.location_id is None
                or self.location.location_type != Location.LocationType.STORAGE
            ):
                raise ValidationError(
                    {"location": "Active pallets require a storage location."}
                )
        elif self.location_id is not None:
            raise ValidationError(
                {"location": "Inactive pallets cannot have a location."}
            )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.pallet_number


class StockMovement(models.Model):
    """Append-only audit trail for every load and unload."""

    class Action(models.TextChoices):
        LOAD = "LOAD", "Load"
        UNLOAD = "UNLOAD", "Unload"

    action = models.CharField(max_length=16, choices=Action.choices)
    pallet = models.ForeignKey(Pallet, on_delete=models.PROTECT, related_name="movements")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="movements")
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="movements",
    )
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-timestamp", "-id")

    def __str__(self):
        return f"{self.action} {self.pallet_id} @ {self.location_id}"


class Shuttle(models.Model):
    identifier = models.CharField(max_length=32, unique=True)
    status = models.CharField(max_length=32)
    battery_level = models.PositiveSmallIntegerField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("identifier",)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(battery_level__lte=100),
                name="shuttle_battery_lte_100",
            )
        ]

    def __str__(self):
        return self.identifier


class DailyOccupancySnapshot(models.Model):
    date = models.DateField(unique=True)
    occupied_count = models.PositiveSmallIntegerField()
    free_count = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ("date",)
        constraints = [
            models.CheckConstraint(
                condition=models.Q(occupied_count__lte=24),
                name="snapshot_occupied_lte_24",
            ),
            models.CheckConstraint(
                condition=models.Q(free_count__lte=24),
                name="snapshot_free_lte_24",
            ),
            models.CheckConstraint(
                condition=Q(occupied_count=Value(24) - F("free_count")),
                name="snapshot_counts_sum_24",
            ),
        ]

    def __str__(self):
        return str(self.date)
