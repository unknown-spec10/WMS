from django.contrib.auth import authenticate, get_user_model
from django.db import IntegrityError
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError

from .permissions import IsAdminRole
from .serializers import (
    LoginSerializer,
    RefreshSerializer,
    MeSerializer,
    UserCreateSerializer,
    UserReadSerializer,
    UserUpdateSerializer,
    user_payload,
)
from .tokens import (
    INVALID_REFRESH_MESSAGE,
    VersionedTokenObtainPairSerializer,
    VersionedTokenRefreshSerializer,
)

User = get_user_model()


class LoginView(APIView):
    """Public: exchange username/password for a versioned JWT pair."""

    permission_classes = ()
    authentication_classes = ()

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = authenticate(request, **serializer.validated_data)
        if user is None or not user.is_active:
            return Response(
                {"detail": "No active account found with the given credentials."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        refresh = VersionedTokenObtainPairSerializer.get_token(user)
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
    # An expired/invalid Authorization header must not affect refresh requests.
    authentication_classes = ()

    def post(self, request):
        input_serializer = RefreshSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)

        try:
            serializer = VersionedTokenRefreshSerializer(
                data={"refresh": input_serializer.validated_data["refresh"]}
            )
            serializer.is_valid(raise_exception=True)
        except (AuthenticationFailed, TokenError, DRFValidationError):
            return Response(
                {"detail": INVALID_REFRESH_MESSAGE},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        return Response(
            {"access": serializer.validated_data["access"]},
            status=status.HTTP_200_OK,
        )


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
        try:
            user = serializer.save()
        except IntegrityError:
            # Another admin created the same username between validation and save.
            return Response(
                {"username": ["A user with that username already exists."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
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

        serializer = UserUpdateSerializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        # Guards run on validated data so string/int spellings of false cannot slip through.
        if user.pk == request.user.pk:
            updates = serializer.validated_data
            if "is_active" in updates and not updates["is_active"]:
                return Response(
                    {"detail": "You cannot deactivate your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if "role" in updates and updates["role"] != user.role:
                return Response(
                    {"detail": "You cannot demote your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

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
