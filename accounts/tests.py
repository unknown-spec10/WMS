from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from warehouse.models import Location, Pallet, StockMovement

User = get_user_model()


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
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_health_is_public(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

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
        token = RefreshToken.for_user(user).access_token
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
        token = RefreshToken.for_user(self.admin).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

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

        token = RefreshToken.for_user(self.admin).access_token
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
