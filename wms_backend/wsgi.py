"""WSGI config for the WMS backend project (used by gunicorn)."""
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "wms_backend.settings")

application = get_wsgi_application()
