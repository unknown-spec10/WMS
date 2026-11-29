from rest_framework import serializers

from .models import Pallet, StockMovement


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
