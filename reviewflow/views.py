"""JSON API views.

Views are intentionally thin: they parse the request body, delegate to the
service layer, and serialize the result. All errors bubble up as ``ApiError``
subclasses handled by ``JsonErrorMiddleware``; method mismatches are handled by
the ``require_methods`` decorator below so a wrong HTTP verb returns JSON (not
Django's built-in HTML 405 page).
"""
import functools
import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import services
from .errors import ValidationError


def require_methods(*methods):
    """Like ``require_http_methods`` but returns a unified JSON 405."""
    allowed = {m.upper() for m in methods}

    def decorator(view):
        @functools.wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method not in allowed:
                from .errors import json_error

                return json_error(
                    f"Method '{request.method}' not allowed.",
                    "method_not_allowed",
                    405,
                    details={"allowed": sorted(allowed)},
                )
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def _parse_json(request):
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValidationError("Request body must be valid JSON.", code="invalid_json")
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object.")
    return data


def _ok(data, status=200):
    return JsonResponse({"data": data}, status=status)


def _parse_int_param(request, name):
    """Read an optional integer query param, or raise a JSON 400 if malformed.

    Returns None when the param is absent/empty so callers can treat it as
    "no filter"; a non-numeric value produces a unified validation error
    instead of an uncaught ValueError -> HTML 500.
    """
    raw = request.GET.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValidationError(
            f"Query parameter '{name}' must be an integer.",
            details={"param": name, "value": raw},
        )


# --- material master ------------------------------------------------------


@csrf_exempt
@require_methods("POST")
def create_material(request):
    data = _parse_json(request)
    material = services.create_material(data)
    return _ok(material.to_dict(), status=201)


@csrf_exempt
@require_methods("POST")
def archive_material(request, material_id):
    material = services.archive_material(material_id)
    return _ok(material.to_dict())


# --- versions -------------------------------------------------------------


@csrf_exempt
@require_methods("POST")
def add_version(request, material_id):
    data = _parse_json(request)
    version = services.add_version(material_id, data)
    return _ok(version.to_dict(), status=201)


@csrf_exempt
@require_methods("POST")
def submit_version(request, version_id):
    version = services.submit_version(version_id)
    return _ok(version.to_dict())


@csrf_exempt
@require_methods("POST")
def approve_version(request, version_id):
    version = services.approve_version(version_id)
    return _ok(version.to_dict())


@csrf_exempt
@require_methods("POST")
def reject_version(request, version_id):
    data = _parse_json(request)
    version = services.reject_version(version_id, data)
    return _ok(version.to_dict())


@csrf_exempt
@require_methods("POST")
def publish_version(request, version_id):
    data = _parse_json(request)
    record = services.publish_version(version_id, data)
    return _ok(record.to_dict(), status=201)


@csrf_exempt
@require_methods("POST")
def withdraw_version(request, version_id):
    data = _parse_json(request)
    record = services.withdraw_version(version_id, data)
    return _ok(record.to_dict(), status=201)


# --- review comments ------------------------------------------------------


@csrf_exempt
@require_methods("POST")
def add_review_comment(request, version_id):
    data = _parse_json(request)
    comment = services.add_review_comment(version_id, data)
    return _ok(comment.to_dict(), status=201)


# --- review tasks ---------------------------------------------------------


@csrf_exempt
@require_methods("POST")
def assign_review_task(request, version_id):
    data = _parse_json(request)
    task = services.assign_review_task(version_id, data)
    return _ok(task.to_dict(), status=201)


@csrf_exempt
@require_methods("POST")
def cancel_review_task(request, task_id):
    task = services.cancel_review_task(task_id)
    return _ok(task.to_dict())


@require_methods("GET")
def list_review_tasks(request, version_id):
    version, tasks = services.list_review_tasks(version_id)
    return _ok(
        {
            "version": version.to_dict(),
            "review_tasks": [t.to_dict() for t in tasks],
        }
    )


# --- rectification closed-loop --------------------------------------------


@csrf_exempt
@require_methods("POST")
def create_rectification(request, comment_id):
    data = _parse_json(request)
    record = services.create_rectification(comment_id, data)
    return _ok(record.to_dict(), status=201)


@csrf_exempt
@require_methods("POST", "PATCH")
def update_rectification(request, rectification_id):
    data = _parse_json(request)
    record = services.update_rectification(rectification_id, data)
    return _ok(record.to_dict())


@csrf_exempt
@require_methods("POST")
def confirm_rectification(request, rectification_id):
    data = _parse_json(request)
    record = services.confirm_rectification(rectification_id, data)
    return _ok(record.to_dict())


@require_methods("GET")
def list_rectifications(request, version_id):
    version, records = services.list_rectifications(version_id)
    return _ok(
        {
            "version": version.to_dict(),
            "rectifications": [r.to_dict() for r in records],
        }
    )


# --- queries --------------------------------------------------------------


@require_methods("GET")
def list_versions(request, material_id):
    material, versions = services.list_versions_with_history(material_id)
    return _ok({"material": material.to_dict(), "versions": versions})


@require_methods("GET")
def active_publications(request):
    material_id = _parse_int_param(request, "material_id")
    records = services.current_active_publications(material_id)
    return _ok({"active_publications": records})


@require_methods("GET")
def pending_review_stats(request):
    stats = services.pending_review_counts_by_business_line()
    return _ok({"pending_by_business_line": stats})
