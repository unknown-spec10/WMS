from django.contrib.auth import authenticate, get_user_model
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from .permissions import IsAdminRole
from .serializers import (
    MeSerializer,
    UserCreateSerializer,
    UserReadSerializer,
    UserUpdateSerializer,
    user_payload,
)

User = get_user_model()


class LoginView(APIView):
    """Public: exchange username/password for a JWT access/refresh pair."""

    permission_classes = ()
    authentication_classes = ()

    def post(self, request):
        username = str(request.data.get("username") or "").strip()
        password = request.data.get("password")

        if not username or not isinstance(password, str) or not password:
            return Response(
                {"detail": "Username and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active:
            return Response(
                {"detail": "No active account found with the given credentials."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": user_payload(user),
            },
            status=status.HTTP_200_OK,
        )


class RefreshView(APIView):
    """Public: rotate an access token from a valid refresh token."""

    permission_classes = ()

    def post(self, request):
        serializer = TokenRefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response({"access": serializer.validated_data["access"]}, status=status.HTTP_200_OK)


class MeView(APIView):
    """Any authenticated user: inspect the live DB row behind the token."""

    def get(self, request):
        return Response(MeSerializer(request.user).data, status=status.HTTP_200_OK)


class UserListCreateView(APIView):
    """Admin only: list users and create new ones."""

    permission_classes = (IsAdminRole,)

    def get(self, request):
        users = User.objects.all().order_by("id")
        return Response(UserReadSerializer(users, many=True).data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = UserCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(user_payload(user), status=status.HTTP_201_CREATED)


class UserDetailView(APIView):
    """Admin only: patch role/password/is_active or soft-revoke a user."""

    permission_classes = (IsAdminRole,)

    def _get_target(self, pk):
        try:
            return User.objects.get(pk=pk)
        except User.DoesNotExist:
            return None

    def patch(self, request, pk):
        user = self._get_target(pk)
        if user is None:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        # Per spec: an admin cannot deactivate or demote their own account.
        if user.pk == request.user.pk:
            new_role = request.data.get("role")
            if new_role is not None and new_role != user.role:
                return Response(
                    {"detail": "You cannot demote your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if "is_active" in request.data and not request.data.get("is_active"):
                return Response(
                    {"detail": "You cannot deactivate your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        serializer = UserUpdateSerializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(user_payload(user), status=status.HTTP_200_OK)

    def delete(self, request, pk):
        user = self._get_target(pk)
        if user is None:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        if user.pk == request.user.pk:
            return Response(
                {"detail": "You cannot delete your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Soft revocation keeps historical StockMovement FKs intact.
        user.is_active = False
        user.save(update_fields=["is_active"])
        return Response(
            {"detail": "User access removed.", "id": user.pk, "is_active": False},
            status=status.HTTP_200_OK,
        )
