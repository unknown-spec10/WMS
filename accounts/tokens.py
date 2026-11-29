"""Version-aware token creation and refresh."""

from django.contrib.auth import get_user_model
from rest_framework_simplejwt.exceptions import AuthenticationFailed, TokenError
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()

INVALID_TOKEN_MESSAGE = "Token is no longer valid."
INVALID_REFRESH_MESSAGE = "Invalid or expired refresh token."


class VersionedTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Add token_version to both the access and refresh token payloads."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["token_version"] = user.token_version
        return token


class VersionedTokenRefreshSerializer(TokenRefreshSerializer):
    """Refuse refresh tokens whose version no longer matches the DB user."""

    def validate(self, attrs):
        try:
            data = super().validate(attrs)
            refresh = RefreshToken(attrs["refresh"])
        except (TokenError, User.DoesNotExist) as exc:
            raise AuthenticationFailed(INVALID_REFRESH_MESSAGE) from exc

        try:
            user = User.objects.get(pk=refresh.payload["user_id"])
        except (KeyError, User.DoesNotExist):
            raise AuthenticationFailed(INVALID_TOKEN_MESSAGE, code="token_invalid")

        if (
            not user.is_active
            or refresh.payload.get("token_version") != user.token_version
        ):
            raise AuthenticationFailed(INVALID_TOKEN_MESSAGE, code="token_version_mismatch")
        return data
