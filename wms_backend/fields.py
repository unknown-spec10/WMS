"""Strict DRF fields: reject non-string JSON values instead of coercing them."""

import re

from rest_framework import serializers

ASCII_DIGITS = re.compile(r"^[0-9]+$")


class StrictCharField(serializers.CharField):
    """Trimmed, non-empty string field that refuses bool/int/float/list/dict."""

    def __init__(self, **kwargs):
        kwargs.setdefault("trim_whitespace", True)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class StrictIntegerField(serializers.IntegerField):
    """Integer field accepting genuine ints or ASCII digit strings only.

    DRF's default IntegerField coerces floats and accepts unicode digits such
    as '²', which later explode inside int(). This field fails with a 400.
    """

    def to_internal_value(self, data):
        if isinstance(data, bool):
            self.fail("invalid")
        if isinstance(data, int):
            value = data
        elif isinstance(data, str) and ASCII_DIGITS.fullmatch(data.strip()):
            value = int(data.strip())
        else:
            self.fail("invalid")

        # Bounds are checked by IntegerField's own min/max validators.
        return value
