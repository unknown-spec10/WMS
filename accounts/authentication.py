"""JWT authentication that binds tokens to the user's current token_version."""

from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed


class VersionedJWTAuthentication(JWTAuthentication):
    """Reject tokens issued before the user's latest password change."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if validated_token.get("token_version") != user.token_version:
            raise AuthenticationFailed(
                "Token is no longer valid.", code="token_version_mismatch"
            )
        return user
