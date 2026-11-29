import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import SimpleTestCase
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken
from wms_backend.test_helpers import versioned_access_token, versioned_refresh_token

from warehouse.models import Location, Pallet, StockMovement

User = get_user_model()
BASE_DIR = Path(__file__).resolve().parent.parent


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


class AuthTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="tech1", password="StrongPass123!", role="TECHNICIAN"
        )

    def authenticate(self, user):
        token = versioned_access_token(user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_health_is_public(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "database": "ok"})

    def test_login_returns_tokens_and_user(self):
        response = self.client.post(
            "/api/auth/login/",
            {"username": "tech1", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("access", body)
        self.assertIn("refresh", body)
        self.assertEqual(
            body["user"],
            {
                "id": self.user.id,
                "username": "tech1",
                "role": "TECHNICIAN",
                "is_active": True,
            },
        )

    def test_login_is_case_sensitive(self):
        User.objects.create_user(
            username="strasse", password="StrongPass123!", role="TECHNICIAN"
        )
        wrong_case = self.client.post(
            "/api/auth/login/",
            {"username": "Straße", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(wrong_case.status_code, 401)

        response = self.client.post(
            "/api/auth/login/",
            {"username": "strasse", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["username"], "strasse")

    def test_login_accepts_full_length_unicode_username(self):
        username = "ß" * 150
        User.objects.create_user(
            username=username, password="StrongPass123!", role="TECHNICIAN"
        )
        response = self.client.post(
            "/api/auth/login/",
            {"username": username, "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

    def test_login_with_invalid_credentials_returns_401(self):
        response = self.client.post(
            "/api/auth/login/",
            {"username": "tech1", "password": "wrong-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_login_with_missing_credentials_returns_400(self):
        response = self.client.post("/api/auth/login/", {"username": "tech1"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_refresh_returns_new_access_token(self):
        login = self.client.post(
            "/api/auth/login/",
            {"username": "tech1", "password": "StrongPass123!"},
            format="json",
        )
        response = self.client.post(
            "/api/auth/refresh/", {"refresh": login.json()["refresh"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())

    def test_me_returns_live_user(self):
        self.authenticate(self.user)
        response = self.client.get("/api/auth/me/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "TECHNICIAN")

    def test_deactivated_users_existing_token_is_rejected(self):
        self.authenticate(self.user)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        response = self.client.get("/api/auth/me/")
        self.assertEqual(response.status_code, 401)


class RBACTests(APITestCase):
    def setUp(self):
        make_locations()
        self.tech = User.objects.create_user(
            username="tech", password="Pass12345!", role="TECHNICIAN"
        )
        self.auditor = User.objects.create_user(
            username="auditor", password="Pass12345!", role="AUDITOR"
        )
        self.admin = User.objects.create_user(
            username="admin", password="Pass12345!", role="ADMIN"
        )
        self.load_data = {
            "pallet_number": "PAL-RBAC",
            "barcode": "BC-RBAC",
            "product_name": "Test Product",
            "quantity": 3,
            "destination": "B2",
        }

    def authenticate(self, user):
        token = versioned_access_token(user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_technician_matrix(self):
        self.authenticate(self.tech)
        self.assertEqual(self.client.get("/api/warehouse/").status_code, 200)
        self.assertEqual(self.client.get("/api/shuttle/").status_code, 200)
        self.assertEqual(self.client.post("/api/pallets/load/", self.load_data, format="json").status_code, 201)
        self.assertEqual(
            self.client.post("/api/pallets/unload/", {"location_code": "B2"}, format="json").status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/dashboard/").status_code, 403)
        self.assertEqual(self.client.get("/api/users/").status_code, 403)

    def test_auditor_matrix(self):
        self.authenticate(self.auditor)
        self.assertEqual(self.client.get("/api/warehouse/").status_code, 200)
        self.assertEqual(self.client.get("/api/shuttle/").status_code, 200)
        self.assertEqual(self.client.get("/api/dashboard/").status_code, 200)
        self.assertEqual(self.client.post("/api/pallets/load/", self.load_data, format="json").status_code, 403)
        self.assertEqual(
            self.client.post("/api/pallets/unload/", {"location_code": "B2"}, format="json").status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/users/").status_code, 403)

    def test_admin_has_full_access(self):
        self.authenticate(self.admin)
        self.assertEqual(self.client.get("/api/warehouse/").status_code, 200)
        self.assertEqual(self.client.get("/api/shuttle/").status_code, 200)
        self.assertEqual(self.client.get("/api/dashboard/").status_code, 200)
        self.assertEqual(self.client.get("/api/users/").status_code, 200)
        self.assertEqual(self.client.post("/api/pallets/load/", self.load_data, format="json").status_code, 201)
        self.assertEqual(
            self.client.post("/api/pallets/unload/", {"location_code": "B2"}, format="json").status_code,
            200,
        )


class UserManagementTests(APITestCase):
    def setUp(self):
        make_locations()
        self.admin = User.objects.create_user(
            username="boss", password="AdminPass123!", role="ADMIN", is_staff=True
        )
        token = versioned_access_token(self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_create_preserves_case_and_allows_case_variant_usernames(self):
        payload = {
            "username": "Straße",
            "password": "InitialPass123!",
            "role": "AUDITOR",
        }
        created = self.client.post("/api/users/", payload, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["username"], "Straße")
        self.assertEqual(User.objects.get(pk=created.json()["id"]).username, "Straße")

        variant = self.client.post(
            "/api/users/", {**payload, "username": "STRASSE"}, format="json"
        )
        self.assertEqual(variant.status_code, 201)
        self.assertEqual(variant.json()["username"], "STRASSE")

    def test_create_accepts_full_length_unicode_username(self):
        response = self.client.post(
            "/api/users/",
            {
                "username": "ß" * 150,
                "password": "InitialPass123!",
                "role": "AUDITOR",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_create_update_password_and_revoke(self):
        created = self.client.post(
            "/api/users/",
            {"username": "newuser", "password": "InitialPass123!", "role": "AUDITOR"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        user_id = created.json()["id"]

        changed = self.client.patch(
            f"/api/users/{user_id}/", {"role": "TECHNICIAN"}, format="json"
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["role"], "TECHNICIAN")

        reset = self.client.patch(
            f"/api/users/{user_id}/", {"password": "NewPass12345!"}, format="json"
        )
        self.assertEqual(reset.status_code, 200)

        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {"username": "newuser", "password": "InitialPass123!"},
                format="json",
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {"username": "newuser", "password": "NewPass12345!"},
                format="json",
            ).status_code,
            200,
        )

        token = versioned_access_token(self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        revoked = self.client.delete(f"/api/users/{user_id}/")
        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(
            revoked.json(),
            {"detail": "User access removed.", "id": user_id, "is_active": False},
        )
        self.assertFalse(User.objects.get(pk=user_id).is_active)

    def test_movement_survives_user_revocation(self):
        target = User.objects.create_user(
            username="worker", password="Pass12345!", role="TECHNICIAN"
        )
        self.client.post(
            "/api/pallets/load/",
            {
                "pallet_number": "PAL-KEEP",
                "barcode": "BC-KEEP",
                "product_name": "Product",
                "quantity": 2,
                "destination": "B3",
            },
            format="json",
        )
        movement = StockMovement.objects.get(pallet__pallet_number="PAL-KEEP")
        self.assertEqual(movement.performed_by, self.admin)

        deleted = self.client.delete(f"/api/users/{target.id}/")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(User.objects.get(pk=target.id).is_active)
        self.assertTrue(StockMovement.objects.filter(pk=movement.pk).exists())

    def test_admin_cannot_modify_or_delete_self(self):
        url = f"/api/users/{self.admin.id}/"
        self.assertEqual(
            self.client.patch(url, {"role": "TECHNICIAN"}, format="json").status_code, 400
        )
        self.assertEqual(
            self.client.patch(url, {"is_active": False}, format="json").status_code, 400
        )
        self.assertEqual(self.client.delete(url).status_code, 400)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "ADMIN")
        self.assertTrue(self.admin.is_active)

    def test_self_deactivation_string_variants_are_rejected(self):
        url = f"/api/users/{self.admin.id}/"
        for payload in (
            {"is_active": "false"},
            {"is_active": False},
            {"is_active": 0},
            {"role": "TECHNICIAN"},
        ):
            with self.subTest(payload=payload):
                response = self.client.patch(url, payload, format="json")
                self.assertEqual(response.status_code, 400)
                self.admin.refresh_from_db()
                self.assertTrue(self.admin.is_active)
                self.assertEqual(self.admin.role, "ADMIN")

    def test_active_status_transitions_bump_version_and_keep_old_tokens_invalid(self):
        target = User.objects.create_user(
            username="toggle_me", password="***", role="TECHNICIAN"
        )
        old_access = versioned_access_token(target)
        old_refresh = versioned_refresh_token(target)
        initial_version = target.token_version
        url = f"/api/users/{target.pk}/"

        for expected_version, active in (
            (initial_version + 1, False),
            (initial_version + 2, True),
        ):
            response = self.client.patch(url, {"is_active": active}, format="json")
            self.assertEqual(response.status_code, 200)
            target.refresh_from_db()
            self.assertEqual(target.token_version, expected_version)
            self.assertEqual(target.is_active, active)

            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_access}")
            self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)
            self.client.credentials()
            self.assertEqual(
                self.client.post(
                    "/api/auth/refresh/", {"refresh": old_refresh}, format="json"
                ).status_code,
                401,
            )
            self.client.credentials(
                HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(self.admin)}"
            )

        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/auth/login/",
                {"username": "toggle_me", "password": "***"},
                format="json",
            ).status_code,
            200,
        )

    def test_password_reset_revokes_existing_access_and_refresh_tokens(self):
        target = User.objects.create_user(
            username="reset_me", password="OldPass123!", role="TECHNICIAN"
        )
        old_access = versioned_access_token(target)
        old_refresh = versioned_refresh_token(target)

        response = self.client.patch(
            f"/api/users/{target.id}/", {"password": "NewPass12345!"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertGreater(User.objects.get(pk=target.pk).token_version, 1)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_access}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

        self.client.credentials()
        refresh_response = self.client.post(
            "/api/auth/refresh/", {"refresh": old_refresh}, format="json"
        )
        self.assertEqual(refresh_response.status_code, 401)

        login = self.client.post(
            "/api/auth/login/",
            {"username": "reset_me", "password": "NewPass12345!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {login.json()['access']}"
        )
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)


class StrictInputTests(APITestCase):
    def test_login_rejects_non_string_credentials(self):
        for data in (
            {"username": 123, "password": "Pass12345!"},
            {"username": "someone", "password": ["Pass12345!"]},
            {"username": "someone", "password": True},
            {},
            [],
        ):
            with self.subTest(data=data):
                response = self.client.post("/api/auth/login/", data, format="json")
                self.assertEqual(response.status_code, 400)

    def test_user_create_rejects_bad_payloads(self):
        admin = User.objects.create_user(
            username="strict_admin", password="AdminPass123!", role="ADMIN"
        )
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(admin)}"
        )
        for data in (
            {"username": "new_one", "password": "short", "role": "AUDITOR"},
            {"username": "new_two", "password": True, "role": "AUDITOR"},
            {"username": ["new_three"], "password": "Pass12345!", "role": "AUDITOR"},
            {"username": "u" * 151, "password": "Pass12345!", "role": "AUDITOR"},
            {"username": "new_four", "password": "Pass12345!", "role": "NOPE"},
            {},
        ):
            with self.subTest(data=data):
                response = self.client.post("/api/users/", data, format="json")
                self.assertEqual(response.status_code, 400)


class DeepJSONInputTests(APITestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        self.user = User.objects.create_user(
            username="deep_json_user", password="***", role="TECHNICIAN"
        )

    @staticmethod
    def nested_body(field, value, depth=10_000):
        return (
            b'{"'
            + field.encode()
            + b'":'
            + b"[" * depth
            + value.encode()
            + b"]" * depth
            + b"}"
        )

    def test_public_endpoints_reject_deeply_nested_json_with_400(self):
        for path, field in (
            ("/api/auth/login/", "username"),
            ("/api/auth/refresh/", "refresh"),
        ):
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    data=self.nested_body(field, "0"),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400)

    def test_authenticated_endpoint_rejects_deeply_nested_json_with_400(self):
        make_locations()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(self.user)}"
        )
        body = (
            b'{"pallet_number":"PAL-DEEP","barcode":"BC-DEEP",'
            b'"product_name":"Deep Product","quantity":'
            + b"[" * 10_000
            + b"1"
            + b"]" * 10_000
            + b',"destination":"B2"}'
        )
        response = self.client.post(
            "/api/pallets/load/",
            data=body,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)


class ProductionConfigTests(SimpleTestCase):
    def test_production_without_secret_key_fails_closed(self):
        env = os.environ.copy()
        env.pop("DJANGO_SECRET_KEY", None)
        env["DJANGO_DEBUG"] = "false"
        result = subprocess.run(
            [sys.executable, "manage.py", "check"],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stdout + result.stderr)


class RefreshHardeningTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="refresh_user", password="Pass12345!", role="TECHNICIAN"
        )

    def test_malformed_refresh_inputs_never_return_500(self):
        for value in (1, 2.5, True, "not-a-jwt", "🔒" * 10, "x" * 5000, [], {}):
            with self.subTest(value=value):
                response = self.client.post(
                    "/api/auth/refresh/", {"refresh": value}, format="json"
                )
                self.assertIn(response.status_code, (400, 401))

    def test_expired_authorization_header_does_not_block_refresh(self):
        expired = AccessToken.for_user(self.user)
        expired.set_exp(lifetime=timedelta(seconds=-60))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired}")

        response = self.client.post(
            "/api/auth/refresh/",
            {"refresh": versioned_refresh_token(self.user)},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())

    def test_refresh_length_is_bounded(self):
        for length, expected_status in ((4096, 401), (4097, 400)):
            with self.subTest(length=length):
                response = self.client.post(
                    "/api/auth/refresh/", {"refresh": "x" * length}, format="json"
                )
                self.assertEqual(response.status_code, expected_status)

    def test_refresh_for_missing_user_returns_401(self):
        refresh = versioned_refresh_token(self.user)
        self.user.delete()

        response = self.client.post(
            "/api/auth/refresh/", {"refresh": refresh}, format="json"
        )
        self.assertEqual(response.status_code, 401)


class UserCreationRaceTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="race_admin", password="***", role="ADMIN"
        )
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {versioned_access_token(self.admin)}"
        )
        self.client.raise_request_exception = False

    def test_database_allows_case_variant_usernames(self):
        User.objects.create_user(
            username="CaseUser", password="***", role="AUDITOR"
        )
        User.objects.create_user(
            username="caseuser", password="***", role="AUDITOR"
        )
        self.assertEqual(User.objects.filter(username__in=["CaseUser", "caseuser"]).count(), 2)

    def test_unrelated_integrity_error_during_create_propagates(self):
        self.client.raise_request_exception = True
        payload = {
            "username": "integrity_victim",
            "password": "InitialPass123!",
            "role": "AUDITOR",
        }
        with patch.object(
            User.objects,
            "create_user",
            side_effect=IntegrityError("CHECK constraint failed: accounts_user.role"),
        ):
            with self.assertRaisesRegex(IntegrityError, "CHECK constraint failed"):
                self.client.post("/api/users/", payload, format="json")

    def test_integrity_error_during_create_returns_400(self):
        payload = {
            "username": "race_user",
            "password": "InitialPass123!",
            "role": "AUDITOR",
        }
        original_create_user = User.objects.create_user

        def create_then_duplicate(**kwargs):
            original_create_user(**kwargs)
            return original_create_user(**kwargs)

        with patch.object(
            User.objects,
            "create_user",
            side_effect=create_then_duplicate,
        ):
            response = self.client.post("/api/users/", payload, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"username": ["A user with that username already exists."]},
        )
