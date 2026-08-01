"""Django settings for the training material review service.

This is a pure JSON API backend: no templates, no admin site customization,
no frontend static asset pipeline. The default admin/staticfiles apps are
intentionally left out to keep the surface area minimal.
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Development-only key. Replace before any real deployment.
SECRET_KEY = "dev-training-review-secret-key-not-for-production"

DEBUG = False

# Allow any host so the service can be reached on port 18104 in review setups.
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "reviewflow",
]

MIDDLEWARE = [
    "django.middleware.common.CommonMiddleware",
    # Custom middleware guarantees every unhandled error becomes JSON instead
    # of Django's default HTML error page.
    "reviewflow.middleware.JsonErrorMiddleware",
]

ROOT_URLCONF = "config.urls"

# No template engine directories are configured because the service only
# emits JSON. An empty backends list keeps Django happy without HTML rendering.
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

AUTH_PASSWORD_VALIDATORS = []

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Custom handlers ensure 404/500 return JSON, never HTML.
