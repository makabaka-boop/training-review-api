"""Domain exceptions and unified JSON error handlers.

Every error surfaced to a client is a JSON object with a stable shape::

    {"error": {"code": "<machine_code>", "message": "<human message>"}}

``ApiError`` subclasses are raised by the service/view layer and translated by
``JsonErrorMiddleware``. The ``handler4xx``/``handler500`` functions cover the
cases Django resolves through its URL error handlers (e.g. unmatched routes),
so no default HTML error page is ever returned.
"""
from django.http import JsonResponse


class ApiError(Exception):
    """Base class for all client-facing errors."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message, code=None, status_code=None, details=None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details

    def to_response(self):
        return json_error(
            self.message, self.code, self.status_code, self.details
        )


class ValidationError(ApiError):
    status_code = 400
    code = "validation_error"


class NotFoundError(ApiError):
    status_code = 404
    code = "not_found"


class ConflictError(ApiError):
    """Illegal state transition or a violated business invariant."""

    status_code = 409
    code = "conflict"


class InvalidTransitionError(ConflictError):
    code = "invalid_transition"


def json_error(message, code="error", status_code=400, details=None):
    payload = {"error": {"code": code, "message": message}}
    if details:
        payload["error"]["details"] = details
    return JsonResponse(payload, status=status_code)


# --- Django URL-resolver error handlers (return JSON, never HTML) ---------


def bad_request(request, exception=None):
    return json_error("Bad request.", "bad_request", 400)


def permission_denied(request, exception=None):
    return json_error("Permission denied.", "permission_denied", 403)


def not_found(request, exception=None):
    return json_error("Resource not found.", "not_found", 404)


def server_error(request):
    return json_error("Internal server error.", "server_error", 500)
