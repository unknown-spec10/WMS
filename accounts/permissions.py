"""Role-based permissions.

JWTAuthentication resolves the access token's ``user_id`` against the database
on every request, so ``request.user`` here is always the live DB row. These
permissions therefore never read a role claim from the token payload.
"""

from rest_framework.permissions import BasePermission

ADMIN = "ADMIN"
AUDITOR = "AUDITOR"
TECHNICIAN = "TECHNICIAN"


class IsAdminRole(BasePermission):
    message = "Administrator access is required."

    def has_permission(self, request, view):
        user = request.user
        return bool(getattr(user, "is_authenticated", False) and getattr(user, "role", None) == ADMIN)


class IsTechnicianOrAdmin(BasePermission):
    message = "Technician or administrator access is required."

    def has_permission(self, request, view):
        user = request.user
        return bool(
            getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) in {TECHNICIAN, ADMIN}
        )


class IsAuditorOrAdmin(BasePermission):
    message = "Auditor or administrator access is required."

    def has_permission(self, request, view):
        user = request.user
        return bool(
            getattr(user, "is_authenticated", False)
            and getattr(user, "role", None) in {AUDITOR, ADMIN}
        )
