"""Middleware that converts unhandled exceptions into unified JSON errors."""
import json
import logging

from django.http import Http404, JsonResponse

from .errors import ApiError, json_error

logger = logging.getLogger(__name__)


class JsonErrorMiddleware:
    """Catch exceptions raised in views and render them as JSON.

    ``ApiError`` instances carry their own status/code. ``Http404`` maps to a
    404 JSON body. Anything else becomes a generic 500 without leaking a
    traceback or Django's HTML debug/error page.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, ApiError):
            return exception.to_response()
        if isinstance(exception, Http404):
            return json_error(str(exception) or "Resource not found.", "not_found", 404)
        if isinstance(exception, json.JSONDecodeError):
            return json_error("Malformed JSON body.", "invalid_json", 400)
        logger.exception("Unhandled exception in request: %s", exception)
        return json_error("Internal server error.", "server_error", 500)
