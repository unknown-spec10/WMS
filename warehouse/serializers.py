from rest_framework import serializers

from wms_backend.fields import StrictCharField, StrictIntegerField

from .models import Pallet, StockMovement


class LoadSerializer(serializers.Serializer):
    pallet_number = StrictCharField(max_length=64)
    barcode = StrictCharField(max_length=64)
    product_name = StrictCharField(max_length=255)
    quantity = StrictIntegerField(min_value=1, max_value=1_000_000)
    destination = StrictCharField(max_length=2)

    def validate_pallet_number(self, value):
        return value.upper()

    def validate_destination(self, value):
        return value.upper()


class UnloadSerializer(serializers.Serializer):
    location_code = StrictCharField(max_length=2)

    def validate_location_code(self, value):
        return value.upper()


class PalletSerializer(serializers.ModelSerializer):
    location_code = serializers.CharField(
        source="location.code", read_only=True, allow_null=True
    )

    class Meta:
        model = Pallet
        fields = (
            "id",
            "pallet_number",
            "barcode",
            "product_name",
            "quantity",
            "location_code",
            "loaded_at",
        )


class StockMovementSerializer(serializers.ModelSerializer):
    pallet_number = serializers.CharField(source="pallet.pallet_number", read_only=True)
    product_name = serializers.CharField(source="pallet.product_name", read_only=True)
    location_code = serializers.CharField(source="location.code", read_only=True)
    performed_by = serializers.CharField(source="performed_by.username", read_only=True)

    class Meta:
        model = StockMovement
        fields = (
            "id",
            "action",
            "pallet_number",
            "product_name",
            "location_code",
            "performed_by",
            "timestamp",
        )
