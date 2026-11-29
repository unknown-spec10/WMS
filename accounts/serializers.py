"""Account serializers and strict user input handling."""

import time

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.db.models import F
from rest_framework import serializers

from wms_backend.fields import StrictCharField

User = get_user_model()


def user_payload(user):
    """Compact shape shared by login, /me and user-management responses."""
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
    }


class LoginSerializer(serializers.Serializer):
    username = StrictCharField(max_length=150)
    password = StrictCharField(max_length=128)


class RefreshSerializer(serializers.Serializer):
    refresh = StrictCharField(max_length=4096)


class UserReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "username", "role", "is_active", "date_joined")
        read_only_fields = fields


class MeSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "username", "role", "is_active")
        read_only_fields = fields


class UserCreateSerializer(serializers.ModelSerializer):
    username = StrictCharField(max_length=150)
    password = StrictCharField(min_length=8, max_length=128, write_only=True)
    role = serializers.ChoiceField(choices=User.Role.choices)

    class Meta:
        model = User
        fields = ("username", "password", "role")

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data["username"],
            password=validated_data["password"],
            role=validated_data["role"],
        )


class UserUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    password = StrictCharField(
        min_length=8, max_length=128, write_only=True, required=False
    )
    is_active = serializers.BooleanField(required=False)

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        updates = dict(validated_data)
        version_bumps = 0
        if password is not None:
            instance.set_password(password)
            updates["password"] = instance.password
            version_bumps += 1
        if "is_active" in updates and updates["is_active"] != instance.is_active:
            version_bumps += 1
        if version_bumps:
            # One SQL statement increments the current DB value atomically,
            # so concurrent resets cannot overwrite each other's version bump.
            updates["token_version"] = F("token_version") + version_bumps
        if updates:
            for attempt in range(6):
                try:
                    User.objects.filter(pk=instance.pk).update(**updates)
                    break
                except OperationalError as exc:
                    message = str(exc).lower()
                    if ("locked" not in message and "busy" not in message) or attempt == 5:
                        raise
                    time.sleep(0.02 * (attempt + 1))
            instance.refresh_from_db()
        return instance
