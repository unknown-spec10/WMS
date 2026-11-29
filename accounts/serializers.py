from django.contrib.auth import get_user_model
from rest_framework import serializers

User = get_user_model()


def user_payload(user):
    """Compact shape shared by login, /me and user-management responses."""
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
    }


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
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    class Meta:
        model = User
        fields = ("username", "password", "role")

    def validate_username(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Username must not be blank.")
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return value

    def validate_role(self, value):
        if value not in User.Role.values:
            raise serializers.ValidationError("Invalid role.")
        return value

    def validate_password(self, value):
        if not value.strip():
            raise serializers.ValidationError("Password must not be blank.")
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data["username"],
            password=validated_data["password"],
            role=validated_data.get("role", User.Role.TECHNICIAN),
        )


class UserUpdateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, trim_whitespace=False)
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    is_active = serializers.BooleanField(required=False)

    class Meta:
        model = User
        fields = ("role", "password", "is_active")

    def validate_password(self, value):
        if not value.strip():
            raise serializers.ValidationError("Password must not be blank.")
        return value

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password is not None:
            instance.set_password(password)
        instance.save()
        return instance
