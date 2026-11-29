"""Idempotent demo data seeder used by the evaluation harness."""

import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from warehouse.models import (
    DailyOccupancySnapshot,
    Location,
    Pallet,
    Shuttle,
    StockMovement,
)

REQUIRED_ENV = (
    "EVAL_ADMIN_USERNAME",
    "EVAL_ADMIN_PASSWORD",
    "EVAL_AUDITOR_USERNAME",
    "EVAL_AUDITOR_PASSWORD",
    "EVAL_TECHNICIAN_USERNAME",
    "EVAL_TECHNICIAN_PASSWORD",
)

SAMPLE_PALLETS = (
    # (pallet_number, barcode, product_name, quantity, location_code)
    ("PAL-1001", "BC-1001", "Stainless Steel Bearings", 12, "B2"),
    ("PAL-1002", "BC-1002", "Corrugated Cartons", 20, "D2"),
    ("PAL-1003", "BC-1003", "Hydraulic Fittings", 8, "C3"),
    ("PAL-1004", "BC-1004", "Safety Gloves", 30, "C4"),
    ("PAL-1005", "BC-1005", "Copper Tubing", 15, "B5"),
    ("PAL-1006", "BC-1006", "Labels and Tags", 25, "D5"),
)

HISTORY_OCCUPIED = (9, 11, 13, 10, 14, 12)


class Command(BaseCommand):
    help = "Seed demo users, locations, shuttle and history without wiping live data."

    def handle(self, *args, **options):
        values = {}
        missing = []
        for name in REQUIRED_ENV:
            value = (os.environ.get(name) or "").strip()
            if not value:
                missing.append(name)
            values[name] = value
        if missing:
            raise CommandError(
                "seed_demo requires all six EVAL_* variables. Missing or empty: "
                + ", ".join(missing)
            )

        User = get_user_model()

        with transaction.atomic():
            # 1. Users: update by username; refresh role, active flag and password.
            admin_user = self._seed_user(
                User,
                values["EVAL_ADMIN_USERNAME"],
                values["EVAL_ADMIN_PASSWORD"],
                "ADMIN",
                is_staff=True,
            )
            self._seed_user(
                User,
                values["EVAL_AUDITOR_USERNAME"],
                values["EVAL_AUDITOR_PASSWORD"],
                "AUDITOR",
            )
            self._seed_user(
                User,
                values["EVAL_TECHNICIAN_USERNAME"],
                values["EVAL_TECHNICIAN_PASSWORD"],
                "TECHNICIAN",
            )

            # 2. All 25 cells; A1 is the transfer point, the rest are storage.
            for col in "ABCDE":
                for row in range(1, 6):
                    code = f"{col}{row}"
                    location_type = (
                        "TRANSFER" if code == "A1" else "STORAGE"
                    )
                    Location.objects.update_or_create(
                        code=code,
                        defaults={
                            "col": col,
                            "row": row,
                            "location_type": location_type,
                        },
                    )

            # 3. Shuttle.
            Shuttle.objects.update_or_create(
                identifier="SH-001",
                defaults={"status": "Available", "battery_level": 87},
            )

            # 4. Sample pallets only on a completely fresh warehouse.
            if StockMovement.objects.count() == 0:
                for number, barcode, product, quantity, code in SAMPLE_PALLETS:
                    location = Location.objects.get(code=code)
                    already_placed = Pallet.objects.filter(
                        is_active=True, location=location
                    ).exists()
                    number_taken = Pallet.objects.filter(
                        is_active=True, pallet_number=number
                    ).exists()
                    if already_placed or number_taken:
                        continue
                    pallet = Pallet.objects.create(
                        pallet_number=number,
                        barcode=barcode,
                        product_name=product,
                        quantity=quantity,
                        location=location,
                        is_active=True,
                    )
                    StockMovement.objects.create(
                        action="LOAD",
                        pallet=pallet,
                        location=location,
                        performed_by=admin_user,
                    )

            # 5. Six historical snapshots; today is always computed live.
            today = timezone.localdate()
            for offset, occupied in enumerate(HISTORY_OCCUPIED, start=6):
                day = today - timedelta(days=offset)
                DailyOccupancySnapshot.objects.get_or_create(
                    date=day,
                    defaults={"occupied_count": occupied, "free_count": 24 - occupied},
                )

        self.stdout.write(self.style.SUCCESS("seed_demo completed (idempotent)."))

    @staticmethod
    def _seed_user(User, username, password, role, is_staff=False):
        user, _ = User.objects.update_or_create(
            username=username,
            defaults={"role": role, "is_active": True, "is_staff": is_staff},
        )
        # Only bump token_version when the password actually changed, so
        # unchanged re-runs do not invalidate live tokens.
        if not user.check_password(password):
            user.set_password(password)
            user.token_version += 1
            user.save(update_fields=["password", "token_version"])
        return user
