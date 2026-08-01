"""Root URL configuration.

All API endpoints live under /api/ and are provided by the reviewflow app.
Custom error handlers guarantee JSON responses for 400/403/404/405/500 so the
service never leaks Django's default HTML error pages.
"""
from django.urls import include, path

from reviewflow import errors

urlpatterns = [
    path("api/", include("reviewflow.urls")),
]

handler400 = errors.bad_request
handler403 = errors.permission_denied
handler404 = errors.not_found
handler500 = errors.server_error
