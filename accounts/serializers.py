from django.contrib.auth import get_user_model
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
        if User.objects.filter(username__iexact=value).exists():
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
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password is not None:
            instance.set_password(password)
            # All previously issued tokens carry the old version and now fail.
            instance.token_version += 1
        instance.save()
        return instance
