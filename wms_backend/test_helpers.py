"""Shared helpers for tests that need a versioned JWT access token."""

from accounts.tokens import VersionedTokenObtainPairSerializer


def versioned_access_token(user):
    refresh = VersionedTokenObtainPairSerializer.get_token(user)
    return str(refresh.access_token)


def versioned_refresh_token(user):
    return str(VersionedTokenObtainPairSerializer.get_token(user))
