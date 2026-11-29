"""Request parsers with bounded failure behavior for malformed JSON."""

from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser


class RecursionSafeJSONParser(JSONParser):
    """Turn excessive JSON nesting into a client error instead of HTTP 500."""

    def parse(self, stream, media_type=None, parser_context=None):
        try:
            return super().parse(stream, media_type, parser_context)
        except RecursionError as exc:
            raise ParseError("JSON nesting is too deep.") from exc
