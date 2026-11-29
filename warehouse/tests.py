import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from wms_backend.test_helpers import versioned_access_token, versioned_refresh_token

from warehouse.models import (
    DailyOccupancySnapshot,
    Location,
    Pallet,
    Shuttle,
    StockMovement,
)
from warehouse.views import build_history

User = get_user_model()

SEED_ENV = {
    "EVAL_ADMIN_USERNAME": "seed_admin",
    "EVAL_ADMIN_PASSWORD": "AdminSeed123!",
    "EVAL_AUDITOR_USERNAME": "seed_auditor",
    "EVAL_AUDITOR_PASSWORD": "AuditorSeed123!",
    "EVAL_TECHNICIAN_USERNAME": "seed_tech",
    "EVAL_TECHNICIAN_PASSWORD": "TechSeed123!",
}


def make_locations():
    for col in "ABCDE":
        for row in range(1, 6):
            code = f"{col}{row}"
            Location.objects.create(
                code=code,
                col=col,
                row=row,
                location_type="TRANSFER" if code == "A1" else "STORAGE",
            )


class PalletModelValidationTests(APITestCase):
    def setUp(self):
        make_locations()

    @staticmethod
    def pallet(**overrides):
        data = {
            "pallet_number": "PAL-MODEL",
            "barcode": "BC-MODEL",
            "product_name": "Model Product",
            "quantity": 1,
        }
        data.update(overrides)
        return Pallet(**data)

    def test_active_pallet_requires_storage_location(self):
        for location in (None, Location.objects.get(code="A1")):
            with self.subTest(location=location):
                pallet = self.pallet(location=location, is_active=True)
                with self.assertRaises(ValidationError) as raised:
                    pallet.full_clean()
                self.assertIn("location", raised.exception.message_dict)

    def test_inactive_pallet_requires_null_location(self):
        pallet = self.pallet(
            location=Location.objects.get(code="B2"), is_active=False
        )
        with self.assertRaises(ValidationError) as raised:
            pallet.full_clean()
        self.assertIn("location", raised.exception.message_dict)

    def test_valid_active_and_inactive_states_pass_model_validation(self):
        self.pallet(
            pallet_number="PAL-ACTIVE",
            location=Location.objects.get(code="B2"),
            is_active=True,
        ).full_clean()
        self.pallet(
            pallet_number="PAL-INACTIVE", location=None, is_active=False
        ).full_clean()

    def test_save_enforces_location_invariants(self):
        invalid_pallets = (
            self.pallet(pallet_number="PAL-NO-LOCATION", location=None),
            self.pallet(
                pallet_number="PAL-TRANSFER",
                location=Location.objects.get(code="A1"),
            ),
            self.pallet(
                pallet_number="PAL-INACTIVE-LOCATION",
                location=Location.objects.get(code="B2"),
                is_active=False,
            ),
        )
        for pallet in invalid_pallets:
            with self.subTest(pallet_number=pallet.pallet_number):
                with self.assertRaises(ValidationError):
                    pallet.save()


class WarehouseOperationsTests(APITestCase):
    def setUp(self):
        make_locations()
        self.user = User.objects.create_user(
            username="tech", password="Pass12345!", role="TECHNICIAN"
        )
        token = versioned_access_token(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.payload = {
            "pallet_number": "PAL-001",
            "barcode": "BC-001",
            "product_name": "Widget",
            "quantity": 5,
            "destination": "B2",
        }

    def load(self, **overrides):
        data = dict(self.payload)
        data.update(overrides)
        return self.client.post("/api/pallets/load/", data, format="json")

    def unload(self, code):
        return self.client.post(
            "/api/pallets/unload/", {"location_code": code}, format="json"
        )

    def test_load_into_free_cell(self):
        response = self.load(pallet_number=" pal-001 ", destination=" b2 ")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["pallet"]["pallet_number"], "PAL-001")
        self.assertEqual(response.json()["location_code"], "B2")

        grid = self.client.get("/api/warehouse/").json()
        cell = next(item for item in grid["locations"] if item["code"] == "B2")
        self.assertEqual(cell["status"], "OCCUPIED")
        self.assertEqual(grid["summary"]["occupied"], 1)
        self.assertEqual(grid["summary"]["free"], 23)
        self.assertTrue(
            StockMovement.objects.filter(action="LOAD", pallet__pallet_number="PAL-001").exists()
        )

    def test_load_into_occupied_cell_conflicts(self):
        self.assertEqual(self.load().status_code, 201)
        second = self.load(pallet_number="PAL-002")
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["detail"], "Location B2 is already occupied.")

    def test_load_into_transfer_point_is_rejected(self):
        response = self.load(destination="A1")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"],
            "Transfer point A1 cannot be used as a storage destination.",
        )

    def test_load_into_missing_location_is_rejected(self):
        response = self.load(destination="Z9")
        self.assertEqual(response.status_code, 400)

    def test_duplicate_active_pallet_number_conflicts(self):
        self.assertEqual(self.load().status_code, 201)
        duplicate = self.load(pallet_number=" pal-001 ", destination="C2")
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(
            duplicate.json()["detail"],
            "An active pallet with number PAL-001 already exists.",
        )

    def test_invalid_load_payloads_are_rejected(self):
        bad_payloads = [
            {key: value for key, value in self.payload.items() if key != "pallet_number"},
            {**self.payload, "pallet_number": "   "},
            {**self.payload, "barcode": ""},
            {**self.payload, "product_name": "  "},
            {**self.payload, "destination": ""},
            {**self.payload, "quantity": 0},
            {**self.payload, "quantity": -5},
            {**self.payload, "quantity": "abc"},
            {**self.payload, "quantity": 2.5},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/pallets/load/", payload, format="json"
                )
                self.assertEqual(response.status_code, 400)

    def test_unload_marks_pallet_inactive(self):
        self.assertEqual(self.load().status_code, 201)
        response = self.unload(" b2 ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["unloaded_pallet_number"], "PAL-001")

        grid = self.client.get("/api/warehouse/").json()
        cell = next(item for item in grid["locations"] if item["code"] == "B2")
        self.assertEqual(cell["status"], "FREE")
        pallet = Pallet.objects.get(pallet_number="PAL-001")
        self.assertFalse(pallet.is_active)
        self.assertIsNone(pallet.location)
        self.assertIsNotNone(pallet.unloaded_at)
        self.assertTrue(
            StockMovement.objects.filter(action="UNLOAD", pallet=pallet).exists()
        )

    def test_pallet_number_can_be_reused_after_unload(self):
        self.assertEqual(self.load().status_code, 201)
        self.assertEqual(self.unload("B2").status_code, 200)
        reused = self.load(destination="C2")
        self.assertEqual(reused.status_code, 201)
        self.assertEqual(Pallet.objects.filter(pallet_number="PAL-001").count(), 2)

    def test_unload_free_missing_and_transfer_locations(self):
        self.assertEqual(self.unload("B2").status_code, 409)
        self.assertEqual(self.unload("A1").status_code, 400)
        self.assertEqual(self.unload("Z9").status_code, 400)

    def test_integrity_error_is_reported_as_conflict(self):
        # Create the conflicting pallet first, then hide it from the pre-check
        # so the database's partial unique constraint is what rejects the load.
        self.assertEqual(self.load().status_code, 201)
        original_filter = Pallet.objects.filter

        def fake_filter(*args, **kwargs):
            if "pallet_number" in kwargs:
                return Pallet.objects.none()
            return original_filter(*args, **kwargs)

        with patch.object(Pallet.objects, "filter", fake_filter):
            response = self.load()
        self.assertEqual(response.status_code, 409)


class WarehousePalletDetailTests(APITestCase):
    def setUp(self):
        make_locations()
        self.pallet = Pallet.objects.create(
            pallet_number="PAL-DETAIL",
            barcode="BC-DETAIL",
            product_name="Detail Product",
            quantity=7,
            location=Location.objects.get(code="B2"),
        )
        self.users = {
            role: User.objects.create_user(
                username=f"user_{role.lower()}",
                password="Pass12345!",
                role=role,
            )
            for role in ("TECHNICIAN", "AUDITOR", "ADMIN")
        }

    def test_nested_pallet_details_for_all_authenticated_roles(self):
        for role, user in self.users.items():
            with self.subTest(role=role):
                token = versioned_access_token(user)
                self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
                response = self.client.get("/api/warehouse/")
                self.assertEqual(response.status_code, 200)

                cells = {item["code"]: item for item in response.json()["locations"]}
                self.assertEqual(cells["B2"]["status"], "OCCUPIED")
                pallet = cells["B2"]["pallet"]
                self.assertIsNotNone(pallet)
                self.assertEqual(
                    set(pallet),
                    {
                        "id",
                        "pallet_number",
                        "barcode",
                        "product_name",
                        "quantity",
                        "loaded_at",
                    },
                )
                self.assertEqual(pallet["id"], self.pallet.id)
                self.assertEqual(pallet["pallet_number"], "PAL-DETAIL")
                self.assertEqual(pallet["barcode"], "BC-DETAIL")
                self.assertEqual(pallet["product_name"], "Detail Product")
                self.assertEqual(pallet["quantity"], 7)
                self.assertIsNotNone(pallet["loaded_at"])

                self.assertEqual(cells["A1"]["status"], "TRANSFER")
                self.assertIsNone(cells["A1"]["pallet"])
                self.assertEqual(cells["B3"]["status"], "FREE")
                self.assertIsNone(cells["B3"]["pallet"])


class DashboardTests(APITestCase):
    def setUp(self):
        make_locations()
        # Admin can read the dashboard and also perform the loads used below.
        self.user = User.objects.create_user(
            username="dashboard_admin", password="Pass12345!", role="ADMIN"
        )
        token = versioned_access_token(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        today = timezone.localdate()
        for offset in range(6, 0, -1):
            DailyOccupancySnapshot.objects.create(
                date=today - timedelta(days=offset), occupied_count=9, free_count=15
            )

    def test_dashboard_uses_repeatable_read_on_postgresql(self):
        isolation_sql = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
        statements = []
        original_cursor = connection.cursor

        class RecordingCursor:
            def __init__(self):
                self.cursor = original_cursor()

            def __enter__(self):
                self.cursor.__enter__()
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return self.cursor.__exit__(exc_type, exc_value, traceback)

            def execute(self, sql, params=None):
                if sql == isolation_sql:
                    statements.append(sql)
                    return None
                return self.cursor.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self.cursor, name)

        with (
            patch.object(connection, "vendor", "postgresql"),
            patch.object(
                connection,
                "cursor",
                side_effect=lambda: RecordingCursor(),
            ),
        ):
            response = self.client.get("/api/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(isolation_sql, statements)

    def test_history_has_seven_chronological_days_balanced_to_24(self):
        response = self.client.get("/api/dashboard/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        history = body["history"]
        self.assertEqual(len(history), 7)
        self.assertEqual(history[-1]["date"], timezone.localdate().isoformat())
        self.assertTrue(history[-1]["is_live"])
        for day in history:
            self.assertEqual(day["occupied"] + day["free"], 24)

    def test_live_counts_change_today_bar(self):
        before = self.client.get("/api/dashboard/").json()
        self.assertEqual(before["current"]["occupied"], 0)
        self.assertEqual(before["history"][-1]["occupied"], 0)

        loaded = self.client.post(
            "/api/pallets/load/",
            {
                "pallet_number": "PAL-LIVE",
                "barcode": "BC-LIVE",
                "product_name": "Live Product",
                "quantity": 1,
                "destination": "B2",
            },
            format="json",
        )
        self.assertEqual(loaded.status_code, 201)
        after_load = self.client.get("/api/dashboard/").json()
        self.assertEqual(after_load["current"]["occupied"], 1)
        self.assertEqual(after_load["history"][-1]["occupied"], 1)
        self.assertEqual(after_load["current"]["free"], 23)

        self.client.post(
            "/api/pallets/unload/", {"location_code": "B2"}, format="json"
        )
        after_unload = self.client.get("/api/dashboard/").json()
        self.assertEqual(after_unload["current"]["occupied"], 0)
        self.assertEqual(after_unload["history"][-1]["occupied"], 0)

    def test_history_uses_supplied_occupied_count(self):
        history = build_history(timezone.localdate(), occupied=5)

        self.assertEqual(history[-1]["occupied"], 5)
        self.assertEqual(history[-1]["free"], 19)
        self.assertTrue(history[-1]["is_live"])

    def test_live_counts_use_materialized_state(self):
        Pallet.objects.create(
            pallet_number="PAL-CONSISTENT",
            barcode="BC-CONSISTENT",
            product_name="Consistent Product",
            quantity=1,
            location=Location.objects.get(code="B2"),
        )

        with patch(
            "warehouse.views.occupancy_counts", return_value=(0, 24)
        ) as separate_count:
            dashboard = self.client.get("/api/dashboard/").json()
            warehouse = self.client.get("/api/warehouse/").json()

        self.assertEqual(dashboard["current"]["occupied"], 1)
        self.assertEqual(dashboard["current"]["free"], 23)
        self.assertEqual(len(dashboard["active_pallets"]), 1)
        self.assertEqual(dashboard["history"][-1]["occupied"], 1)
        self.assertEqual(dashboard["history"][-1]["free"], 23)
        self.assertEqual(warehouse["summary"]["occupied"], 1)
        self.assertEqual(warehouse["summary"]["free"], 23)
        occupied_cells = [
            item for item in warehouse["locations"] if item["status"] == "OCCUPIED"
        ]
        self.assertEqual(len(occupied_cells), 1)
        separate_count.assert_not_called()

    def test_missing_snapshot_still_returns_seven_days(self):
        DailyOccupancySnapshot.objects.all().delete()
        history = self.client.get("/api/dashboard/").json()["history"]
        self.assertEqual(len(history), 7)
        for day in history:
            self.assertEqual(day["occupied"] + day["free"], 24)

    def test_snapshot_consistency_between_dashboard_and_warehouse(self):
        for number, cell in (("SNAP-1", "B2"), ("SNAP-2", "C2")):
            response = self.client.post(
                "/api/pallets/load/",
                {
                    "pallet_number": number,
                    "barcode": f"BC-{number}",
                    "product_name": "Snapshot Product",
                    "quantity": 1,
                    "destination": cell,
                },
                format="json",
            )
            self.assertEqual(response.status_code, 201)

        dashboard = self.client.get("/api/dashboard/").json()
        live_count = len(dashboard["active_pallets"])
        self.assertEqual(dashboard["current"]["occupied"], live_count)
        self.assertEqual(dashboard["current"]["free"], 24 - live_count)
        self.assertEqual(dashboard["history"][-1]["occupied"], live_count)

        warehouse = self.client.get("/api/warehouse/").json()
        occupied_cells = [
            item for item in warehouse["locations"] if item["status"] == "OCCUPIED"
        ]
        self.assertEqual(warehouse["summary"]["occupied"], len(occupied_cells))
        self.assertEqual(warehouse["summary"]["free"], 24 - len(occupied_cells))
        self.assertEqual(warehouse["summary"]["occupied"], live_count)


class SeedCommandTests(APITestCase):
    def test_seed_is_idempotent_and_preserves_live_data(self):
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
            call_command("seed_demo", verbosity=0)

        self.assertEqual(User.objects.count(), 3)
        self.assertEqual(Location.objects.count(), 25)
        self.assertEqual(Shuttle.objects.count(), 1)
        self.assertEqual(Pallet.objects.filter(is_active=True).count(), 6)
        self.assertEqual(StockMovement.objects.count(), 6)
        self.assertEqual(DailyOccupancySnapshot.objects.count(), 6)

        extra_user = User.objects.create_user(
            username="non_demo", password="Pass12345!", role="AUDITOR"
        )
        extra_pallet = Pallet.objects.create(
            pallet_number="EXTRA-1",
            barcode="BC-EXTRA",
            product_name="Extra",
            quantity=1,
            location=Location.objects.get(code="E5"),
        )
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)

        self.assertTrue(User.objects.filter(pk=extra_user.pk).exists())
        self.assertTrue(Pallet.objects.filter(pk=extra_pallet.pk).exists())
        self.assertEqual(User.objects.count(), 4)
        self.assertEqual(Pallet.objects.filter(is_active=True).count(), 7)

    def test_seed_accepts_full_length_unicode_username(self):
        env = dict(SEED_ENV, EVAL_ADMIN_USERNAME="ß" * 150)
        with patch.dict(os.environ, env):
            call_command("seed_demo", verbosity=0)
        self.assertTrue(User.objects.filter(username="ß" * 150).exists())

    def test_seed_preserves_case_sensitive_demo_usernames(self):
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        uppercase_env = {
            name: value.upper() if name.endswith("USERNAME") else value
            for name, value in SEED_ENV.items()
        }
        with patch.dict(os.environ, uppercase_env):
            call_command("seed_demo", verbosity=0)

        self.assertEqual(User.objects.count(), 6)
        self.assertEqual(
            set(User.objects.values_list("username", flat=True)),
            {
                "seed_admin", "seed_auditor", "seed_tech",
                "SEED_ADMIN", "SEED_AUDITOR", "SEED_TECH",
            },
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {
                    "username": uppercase_env["EVAL_ADMIN_USERNAME"],
                    "password": uppercase_env["EVAL_ADMIN_PASSWORD"],
                },
                format="json",
            ).status_code,
            200,
        )

    def test_seed_role_reset_bumps_version_and_revokes_old_tokens(self):
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        target = User.objects.get(username="seed_auditor")
        target.role = "TECHNICIAN"
        target.save(update_fields=["role"])
        old_access = versioned_access_token(target)
        old_refresh = versioned_refresh_token(target)
        initial_version = target.token_version

        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        target.refresh_from_db()
        self.assertEqual(target.role, "AUDITOR")
        self.assertEqual(target.token_version, initial_version + 1)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_access}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/auth/refresh/", {"refresh": old_refresh}, format="json"
            ).status_code,
            401,
        )

    def test_seed_reactivation_does_not_revive_pre_deactivation_tokens(self):
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        target = User.objects.get(username="seed_tech")
        old_access = versioned_access_token(target)
        old_refresh = versioned_refresh_token(target)
        initial_version = target.token_version
        admin = User.objects.create_user(
            username="seed_revoke_admin", password="***", role="ADMIN"
        )
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(admin)}"
        )
        self.assertEqual(self.client.delete(f"/api/users/{target.pk}/").status_code, 200)

        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        target.refresh_from_db()
        self.assertTrue(target.is_active)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_access}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/auth/refresh/", {"refresh": old_refresh}, format="json"
            ).status_code,
            401,
        )
        self.assertEqual(target.token_version, initial_version + 2)

    def test_seed_updates_demo_password_when_env_changes(self):
        with patch.dict(os.environ, SEED_ENV):
            call_command("seed_demo", verbosity=0)
        changed_env = dict(SEED_ENV, EVAL_ADMIN_PASSWORD="ChangedAdmin123!")
        with patch.dict(os.environ, changed_env):
            call_command("seed_demo", verbosity=0)

        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {"username": "seed_admin", "password": "AdminSeed123!"},
                format="json",
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {"username": "seed_admin", "password": "ChangedAdmin123!"},
                format="json",
            ).status_code,
            200,
        )

    def test_seed_fails_loudly_without_all_env_variables(self):
        empty_env = {name: "" for name in SEED_ENV}
        with patch.dict(os.environ, empty_env):
            with self.assertRaises(CommandError):
                call_command("seed_demo", verbosity=0)


class StrictInputValidationTests(APITestCase):
    def setUp(self):
        make_locations()
        self.user = User.objects.create_user(
            username="strict_tech", password="Pass12345!", role="TECHNICIAN"
        )
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(self.user)}"
        )
        self.base = {
            "pallet_number": "PAL-STRICT",
            "barcode": "BC-STRICT",
            "product_name": "Strict Product",
            "quantity": 1,
            "destination": "B2",
        }

    def test_malformed_load_payloads_return_400(self):
        for value in ("²", 10**30, True, [], {}, 2.5, -1, 0, "abc", "X" * 65):
            with self.subTest(field="quantity", value=value):
                response = self.client.post(
                    "/api/pallets/load/", {**self.base, "quantity": value}, format="json"
                )
                self.assertEqual(response.status_code, 400)

        for field, value in (
            ("pallet_number", 123),
            ("barcode", ["B"]),
            ("product_name", {"name": "x"}),
            ("destination", ["B2"]),
            ("pallet_number", "X" * 65),
            ("barcode", "X" * 65),
            ("product_name", "X" * 256),
            ("destination", "B22"),
        ):
            with self.subTest(field=field, value=value):
                response = self.client.post(
                    "/api/pallets/load/", {**self.base, field: value}, format="json"
                )
                self.assertEqual(response.status_code, 400)

        for payload in ({}, []):
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/pallets/load/", payload, format="json"
                )
                self.assertEqual(response.status_code, 400)

    def test_very_long_digit_quantity_returns_400(self):
        for digit_count in (4301, 5000):
            with self.subTest(digit_count=digit_count):
                response = self.client.post(
                    "/api/pallets/load/",
                    {**self.base, "quantity": "9" * digit_count},
                    format="json",
                )
                self.assertEqual(response.status_code, 400)

    def test_malformed_unload_payloads_return_400(self):
        for payload in (
            {"location_code": 12},
            {"location_code": ["B2"]},
            {"location_code": {}},
            {"location_code": "B22"},
            {},
            [],
        ):
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/pallets/unload/", payload, format="json"
                )
                self.assertEqual(response.status_code, 400)


class ConcurrencyTests(TransactionTestCase):
    """Real file-backed SQLite stress tests with parallel API clients."""

    databases = {"default"}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "stress.sqlite3")
        cls._db_override = override_settings(
            DATABASES={
                "default": {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": cls._db_path,
                    "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"},
                }
            }
        )
        cls._db_override.enable()
        call_command("migrate", verbosity=0, database="default")

    @classmethod
    def tearDownClass(cls):
        connections.close_all()
        cls._db_override.disable()
        super().tearDownClass()
        cls._tmpdir.cleanup()

    def setUp(self):
        make_locations()
        self.user = User.objects.create_user(
            username="stress_tech", password="Pass12345!", role="TECHNICIAN"
        )
        self.token = versioned_access_token(self.user)

    @staticmethod
    def _payload(number, cell):
        return {
            "pallet_number": number,
            "barcode": f"BC-{number}",
            "product_name": "Stress Product",
            "quantity": 1,
            "destination": cell,
        }

    def _post_load(self, payload, barrier):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.token}")
        barrier.wait(timeout=15)
        try:
            response = client.post("/api/pallets/load/", payload, format="json")
            return response.status_code
        finally:
            connections.close_all()

    def _reset_password(self, password, barrier, target_id, admin_token):
        client = APIClient(raise_request_exception=True)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin_token}")
        barrier.wait(timeout=15)
        try:
            response = client.patch(
                f"/api/users/{target_id}/", {"password": password}, format="json"
            )
            return response.status_code, response.content.decode()
        finally:
            connections.close_all()

    def test_concurrent_password_resets_do_not_lose_token_version_updates(self):
        admin = User.objects.create_user(
            username="reset_admin", password="***", role="ADMIN"
        )
        admin_token = versioned_access_token(admin)
        initial_version = self.user.token_version
        passwords = [f"ConcurrentPass{i}!" for i in range(8)]
        barrier = threading.Barrier(len(passwords))

        with ThreadPoolExecutor(max_workers=len(passwords)) as pool:
            results = list(
                pool.map(
                    lambda password: self._reset_password(
                        password, barrier, self.user.pk, admin_token
                    ),
                    passwords,
                )
            )

        statuses = [status for status, _ in results]
        self.assertEqual(statuses, [200] * len(passwords), msg=str(results))
        self.user.refresh_from_db()
        self.assertEqual(self.user.token_version, initial_version + len(passwords))
        self.assertTrue(
            any(self.user.check_password(password) for password in passwords)
        )

    def test_two_simultaneous_loads_to_same_cell(self):
        barrier = threading.Barrier(2)
        payloads = [self._payload(f"RACE-{i}", "B2") for i in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda item: self._post_load(item, barrier), payloads))

        self.assertEqual(sorted(statuses), [201, 409])
        self.assertNotIn(500, statuses)
        self.assertEqual(
            Pallet.objects.filter(is_active=True, location__code="B2").count(), 1
        )
        self.assertEqual(StockMovement.objects.filter(action="LOAD").count(), 1)

    def test_twelve_simultaneous_loads_to_distinct_cells(self):
        cells = ["B2", "B3", "B4", "B5", "C1", "C2", "C3", "C4", "C5", "D1", "D2", "D3"]
        barrier = threading.Barrier(len(cells))
        payloads = [self._payload(f"PAR-{i}", cell) for i, cell in enumerate(cells)]

        with ThreadPoolExecutor(max_workers=len(cells)) as pool:
            statuses = list(pool.map(lambda item: self._post_load(item, barrier), payloads))

        self.assertEqual(statuses, [201] * len(cells))
        self.assertNotIn(500, statuses)
        self.assertEqual(Pallet.objects.filter(is_active=True).count(), len(cells))
        self.assertEqual(StockMovement.objects.filter(action="LOAD").count(), len(cells))
        for cell in cells:
            self.assertTrue(
                Pallet.objects.filter(is_active=True, location__code=cell).exists(),
                msg=f"{cell} was not persisted",
            )
