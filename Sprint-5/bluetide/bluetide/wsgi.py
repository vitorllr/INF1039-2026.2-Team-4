"""
WSGI config for bluetide project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.0/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'bluetide.settings')

application = get_wsgi_application()

from bluetideapp.services.inea_auto import start_background_refresh  # noqa: E402

start_background_refresh()
